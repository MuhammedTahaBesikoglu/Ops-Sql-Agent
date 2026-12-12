"""Human-in-the-loop write path (spec §9, Phase 5).

execute_sql (affected orders) -> propose_action -> human_approval (interrupt) -> create_escalations
                                                                            \\-> reject_action

Safety properties:
- Nothing is written before an explicit, schema-validated approval (`approved` must be the
  JSON boolean true and `approved_by` non-empty).
- `human_approval` has no code with side effects before `interrupt()`: LangGraph re-runs the node
  from the top on resume.
- The write itself is a separate node, so a resume never repeats it; if the process dies
  mid-way, a retry skips orders that already have an escalation (checked via a read).
- The DB role is the last line of defense: agent_writer can only INSERT into ops.escalations.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from langchain_core.messages import AIMessage
from langgraph.runtime import Runtime
from langgraph.types import interrupt
from sqlglot import exp

from ops_sql_agent.agent.context import (
    AgentContext,
    ApprovalDecision,
    Priority,
    ToolCallError,
)
from ops_sql_agent.agent.state import AgentState

log = logging.getLogger(__name__)

ACTION = "create_escalation"
MAX_REASON_CHARS = 500
_HIGH_RE = re.compile(r"\b(acil|kritik|urgent)\w*|\byüksek\s+öncelik|\bhigh\s+priority")
_LOW_RE = re.compile(r"\bdüşük\s+öncelik|\blow\s+priority")
PREVIEW_IDS = 10
CHECK_CHUNK = 200
"""Order ids per duplicate-check query (keeps the SQL well under the validator's size limit)."""

NO_ORDER_ID = (
    "Etkilenecek siparişleri bulan sorgu `order_id` kolonu döndürmedi, bu yüzden kayıt "
    "planı hazırlayamadım. Hiçbir kayıt yazılmadı."
)
NO_MATCH = "Bu kriterlere uyan sipariş bulunamadı; eskalasyon kaydı açılmadı."
CHECK_FAILED = (
    "Mevcut eskalasyon kayıtları kontrol edilemedi, bu yüzden işlem durduruldu. Hiçbir kayıt "
    "yazılmadı. Hata: {error}"
)


async def propose_action(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    """Turn the affected-orders result into a concrete plan. Reads only, writes nothing."""
    ctx = runtime.context
    result = state["result"] or {}
    columns = [c.lower() for c in result.get("columns", [])]
    if "order_id" not in columns:
        return _final(NO_ORDER_ID)
    idx = columns.index("order_id")
    order_ids = list(
        dict.fromkeys(str(row[idx]) for row in result.get("rows", []) if row[idx] is not None)
    )
    if result.get("truncated") or len(order_ids) > ctx.max_escalations:
        return _final(
            f"Bu istek {ctx.max_escalations} siparişten fazlasını etkiliyor; tek seferde en fazla "
            f"{ctx.max_escalations} eskalasyon kaydı açabilirim. Kriterleri daraltır mısın? "
            "Hiçbir kayıt yazılmadı."
        )
    if not order_ids:
        return _final(NO_MATCH)

    try:
        existing = await already_escalated(ctx, order_ids)
    except ToolCallError as exc:
        return _final(CHECK_FAILED.format(error=exc.message))
    targets = [o for o in order_ids if o not in existing]
    skipped = [o for o in order_ids if o in existing]
    if not targets:
        return _final(
            f"Bulunan {len(order_ids)} siparişin hepsi için zaten eskalasyon kaydı var; "
            "yeni kayıt açılmadı."
        )

    plan = {
        "action": ACTION,
        "order_ids": targets,
        "count": len(targets),
        "skipped_existing": skipped,
        "reason": escalation_reason(state["question"]),
        "priority": infer_priority(state["question"]),
        "sql": result.get("sql") or state.get("sql"),
        "question": state["question"],
    }
    return {"pending_action": plan}


async def human_approval(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    """Pause until a human decides. No side effects before `interrupt()` (the node re-runs)."""
    plan = state["pending_action"] or {}
    decision = interrupt(
        {"type": "approval_request", "message": approval_message(plan), "action": plan},
        response_schema=ApprovalDecision,
    )
    # With response_schema, LangGraph returns a validated ApprovalDecision (invalid input raises
    # ValidationError and the thread stays paused). Normalise defensively anyway.
    approval = ApprovalDecision.model_validate(decision)
    return {"approval": approval.model_dump()}


async def create_escalations(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    """Write the approved plan through MCP `create_escalation` (agent_writer role)."""
    ctx = runtime.context
    plan = state.get("pending_action") or {}
    approval = state.get("approval") or {}
    if approval.get("approved") is not True or not approval.get("approved_by"):
        return reject_text(state)  # defensive: the graph only routes here after approval

    order_ids: list[str] = list(plan.get("order_ids", []))
    try:
        existing = await already_escalated(ctx, order_ids)  # makes a crash-retry idempotent
    except ToolCallError as exc:
        return {**_final(CHECK_FAILED.format(error=exc.message)), "pending_action": None}

    created: list[int] = []
    error: str | None = None
    for order_id in order_ids:
        if order_id in existing:
            continue
        try:
            record = await ctx.db.create_escalation(
                order_id, plan["reason"], plan["priority"], approval["approved_by"]
            )
        except ToolCallError as exc:
            error = exc.message
            break
        created.append(int(record["id"]))

    write_result = {
        "created_ids": created,
        "skipped_existing": sorted(
            set(plan.get("skipped_existing", [])) | (existing & set(order_ids))
        ),
        "not_written": len(order_ids) - len(created) - len(existing & set(order_ids)),
        "error": error,
    }
    log.info("escalations created: %s (approved_by=%s)", created, approval["approved_by"])
    return {
        **_final(write_summary(plan, approval, write_result)),
        "pending_action": None,
        "write_result": write_result,
    }


async def reject_action(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    """The human said no: write nothing, keep the decision in state as the record."""
    return reject_text(state)


# --- routing ---------------------------------------------------------------------------------


def after_propose(state: AgentState) -> str:
    return "human_approval" if state.get("pending_action") else "end"


def after_approval(state: AgentState) -> str:
    approval = state.get("approval") or {}
    return "create_escalations" if approval.get("approved") is True else "reject_action"


# --- helpers ---------------------------------------------------------------------------------


def escalation_reason(question: str) -> str:
    """The reason stored on each record: the user's own request, verbatim (nothing invented).

    An LLM-drafted reason was tried; with small models it produced confusing text that would
    have been written to every record. The approver sees this text before approving.
    """
    text = " ".join(question.split())
    return f"Talep: {text}"[:MAX_REASON_CHARS]


def infer_priority(question: str) -> Priority:
    """Priority from the request's own words; medium unless the user said otherwise."""
    q = question.casefold()
    if _HIGH_RE.search(q):
        return "high"
    if _LOW_RE.search(q):
        return "low"
    return "medium"


async def already_escalated(ctx: AgentContext, order_ids: list[str]) -> set[str]:
    """Order ids that already have an escalation (read through MCP `run_select`)."""
    found: set[str] = set()
    for start in range(0, len(order_ids), CHECK_CHUNK):
        chunk = order_ids[start : start + CHECK_CHUNK]
        # Built as an AST (values become quoted literals); it still goes through the validator.
        query = (
            exp.select("order_id")
            .distinct()
            .from_("ops.escalations")
            .where(exp.column("order_id").isin(*chunk))
        )
        result = await ctx.db.run_select(query.sql(dialect="postgres"), len(chunk))
        found.update(str(row[0]) for row in result["rows"])
    return found


def approval_message(plan: dict[str, Any]) -> str:
    """Turkish summary of the plan shown to the approver."""
    ids = plan.get("order_ids", [])
    preview = ", ".join(ids[:PREVIEW_IDS]) + (
        f" ... (+{len(ids) - PREVIEW_IDS})" if len(ids) > PREVIEW_IDS else ""
    )
    lines = [
        f"{plan.get('count', 0)} sipariş için eskalasyon kaydı açılacak "
        f"(öncelik: {plan.get('priority')}).",
        f"Sebep: {plan.get('reason')}",
        f"Siparişler: {preview}",
    ]
    if plan.get("skipped_existing"):
        lines.append(
            f"{len(plan['skipped_existing'])} sipariş zaten eskalasyonda olduğu için plana "
            "alınmadı."
        )
    lines += [f"Siparişleri bulan sorgu: {plan.get('sql')}", "Onaylıyor musun?"]
    return "\n".join(lines)


def write_summary(plan: dict[str, Any], approval: dict[str, Any], result: dict[str, Any]) -> str:
    created = result["created_ids"]
    parts = []
    if created:
        span = f"{created[0]}" if len(created) == 1 else f"{created[0]}–{created[-1]}"
        parts.append(
            f"{len(created)} eskalasyon kaydı oluşturuldu (id: {span}, öncelik: "
            f"{plan['priority']}, onaylayan: {approval['approved_by']})."
        )
    else:
        parts.append("Hiç eskalasyon kaydı oluşturulmadı.")
    if result["skipped_existing"]:
        parts.append(f"{len(result['skipped_existing'])} sipariş zaten eskalasyondaydı, atlandı.")
    if result["error"]:
        parts.append(
            f"Hata nedeniyle durdu; kalan {result['not_written']} sipariş için kayıt açılmadı. "
            f"Hata: {result['error']}"
        )
    return " ".join(parts)


def reject_text(state: AgentState) -> dict[str, Any]:
    approval = state.get("approval") or {}
    who = approval.get("approved_by") or "-"
    note = f" Not: {approval['note']}" if approval.get("note") else ""
    text = f"İşlem reddedildi ({who}); hiçbir kayıt yazılmadı.{note}"
    return {**_final(text), "pending_action": None}


def _final(text: str) -> dict[str, Any]:
    return {"final_answer": text, "answer_grounded": None, "messages": [AIMessage(text)]}
