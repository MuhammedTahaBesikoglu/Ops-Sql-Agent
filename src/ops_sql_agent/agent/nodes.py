"""Graph nodes (spec §9). Each node is a small async function over state + runtime context."""

from __future__ import annotations

import logging
import re
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.runtime import Runtime

from ops_sql_agent.agent.context import AgentContext, ToolCallError
from ops_sql_agent.agent.grounding import ungrounded_numbers
from ops_sql_agent.agent.prompts import WRITE_TARGETS_QUESTION, build_schema_context
from ops_sql_agent.agent.schema_selection import (
    invalid_join_conditions,
    join_keys_text,
    parse_relationships,
    refine_selection,
)
from ops_sql_agent.agent.state import AgentState

log = logging.getLogger(__name__)

# Used when the model's table choice is unusable: everything but the large geolocation table.
DEFAULT_TABLES = (
    "olist.orders",
    "olist.customers",
    "olist.order_items",
    "olist.order_payments",
    "olist.order_reviews",
    "olist.products",
    "olist.sellers",
    "olist.product_category_name_translation",
)
DATASET_YEARS = (2016, 2017, 2018)
"""Mentioned in the system prompt, so the answer may repeat them."""

WRITE_NOT_SUPPORTED = (
    "Bu bir yazma isteği, ama yapabildiğim tek yazma işlemi onayınla eskalasyon kaydı açmak. "
    "Kayıt silme veya değiştirme desteklenmiyor. Örnek: \"Ağustos 2018'de 7 günden fazla "
    'geciken siparişler için eskalasyon kaydı aç."'
)
ESCALATION_KEYWORDS = ("eskalasyon", "escalat")
_UNSUPPORTED_WRITE_RE = re.compile(r"\b(sil|kaldır|güncelle|değiştir|düzenle|update|delete)\w*")
OUT_OF_SCOPE_DEFAULT = (
    "Bu istek, sipariş ve operasyon veritabanıyla ilgili değil ya da güvenlik kuralları gereği "
    "yerine getirilemiyor. Siparişler, teslimatlar, satıcılar, ürünler, ödemeler veya yorumlar "
    "hakkında bir soru sorabilirsin."
)
CLARIFY_DEFAULT = (
    "Sorunu biraz daha netleştirebilir misin? Hangi veriyi, hangi dönem için istiyorsun?"
)


async def route(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    """Classify the message; non-read intents get their final answer here."""
    ctx = runtime.context
    question = state["question"]
    reset: dict[str, Any] = {
        "messages": [HumanMessage(question)],
        "relevant_tables": [],
        "schema_context": None,
        "join_keys": None,
        "relationships": [],
        "examples": [],
        "sql": None,
        "sql_error": None,
        "attempts": 0,
        "result": None,
        "pending_action": None,
        "approval": None,
        "write_result": None,
        "final_answer": None,
        "answer_grounded": None,
    }
    try:
        decision = await ctx.llm.route(question, ctx.reference_date)
        intent, reply = decision.intent, decision.reply.strip()
    except Exception:  # noqa: BLE001 - a broken classifier must not block read questions
        log.warning("route classification failed; assuming 'read'", exc_info=True)
        intent, reply = "read", ""

    if intent == "read":
        return {**reset, "intent": "read"}
    if intent == "write" and is_supported_write(question):
        return {**reset, "intent": "write"}
    answer = {
        "write": WRITE_NOT_SUPPORTED,
        "out_of_scope": reply or OUT_OF_SCOPE_DEFAULT,
        "clarify": reply or CLARIFY_DEFAULT,
    }[intent]
    return {
        **reset,
        "intent": intent,
        "final_answer": answer,
        "messages": [HumanMessage(question), AIMessage(answer)],
    }


async def explore_schema(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    """Pick relevant tables (LLM + deterministic join closure) and describe them via MCP.

    With few-shot on, similar verified examples are fetched too: they go into the schema
    context, and the tables their SQL reads join the selection (so every table an example
    uses is also described).
    """
    ctx = runtime.context
    question = state["question"]
    available = await ctx.db.list_tables()
    names = {t["table"] for t in available}
    definitions = await ctx.db.business_definitions()
    joins = parse_relationships(definitions.get("relationships", []))
    examples = await _similar_examples(ctx, question)
    try:
        chosen = await ctx.llm.select_tables(question, available)
    except Exception:  # noqa: BLE001
        log.warning("table selection failed; using defaults", exc_info=True)
        chosen = []
    chosen = [*chosen, *(t for ex in examples for t in ex.get("tables", []))]
    normalised = list(dict.fromkeys(t for t in (_normalise_table(c, names) for c in chosen) if t))
    tables = refine_selection(question, normalised, names, joins)
    if not tables:
        tables = [t for t in DEFAULT_TABLES if t in names]

    described = [await ctx.db.describe_table(t) for t in tables]
    join_keys = join_keys_text(tables, joins) or None
    return {
        "relevant_tables": tables,
        "relationships": definitions.get("relationships", []),
        "join_keys": join_keys,
        "examples": examples,
        "schema_context": build_schema_context(
            described, definitions, join_keys=join_keys, examples=examples
        ),
    }


async def _similar_examples(ctx: AgentContext, question: str) -> list[dict[str, Any]]:
    """Few-shot examples from the MCP server; any failure means no examples, not a failed run."""
    if ctx.few_shot_k <= 0:
        return []
    try:
        return await ctx.db.similar_queries(question, ctx.few_shot_k)
    except Exception:  # noqa: BLE001 - examples are optional help
        log.warning("few-shot lookup failed; continuing without examples", exc_info=True)
        return []


async def generate_sql(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    """First SQL attempt."""
    ctx = runtime.context
    try:
        draft = await ctx.llm.generate_sql(
            sql_question(state), state["schema_context"] or "", ctx.reference_date
        )
    except Exception as exc:  # noqa: BLE001 - malformed model output counts as a failed attempt
        log.warning("generate_sql failed", exc_info=True)
        return {"sql": "", "sql_error": f"Model did not return a valid SQL draft: {exc}"}
    return {"sql": draft.sql, "sql_error": None}


async def execute_sql(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    """Run the current SQL through MCP `run_select`; record success or the error message."""
    ctx = runtime.context
    attempts = state.get("attempts", 0) + 1
    if state.get("sql_error") and not state.get("sql"):
        return {"attempts": attempts}  # nothing to run: the draft itself failed
    joins = parse_relationships(state.get("relationships") or [])
    if bad := invalid_join_conditions(state["sql"] or "", joins):
        return {"attempts": attempts, "sql_error": _join_error(bad, state), "result": None}
    try:
        result = await ctx.db.run_select(state["sql"] or "", _row_limit(state, ctx))
    except ToolCallError as exc:
        return {"attempts": attempts, "sql_error": exc.message, "result": None}
    return {"attempts": attempts, "sql_error": None, "result": result}


async def fix_sql(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    """Ask the model to repair the SQL given the error message."""
    ctx = runtime.context
    try:
        draft = await ctx.llm.fix_sql(
            sql_question(state),
            state["schema_context"] or "",
            ctx.reference_date,
            state.get("sql") or "",
            state.get("sql_error") or "",
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("fix_sql failed", exc_info=True)
        return {"sql": "", "sql_error": f"Model did not return a valid SQL draft: {exc}"}
    return {"sql": draft.sql, "sql_error": None}


async def answer(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    """Turkish answer from the result only; honest failure after the attempt limit."""
    ctx = runtime.context
    result = state.get("result")
    question = state["question"]

    if result is None:
        text = (
            f"Bu soruyu {state.get('attempts', 0)} denemede doğru çalışan bir sorguyla "
            "cevaplayamadım, bu yüzden tahmin yürütmüyorum. Soruyu farklı ifade etmeyi "
            f"deneyebilirsin. Son hata: {state.get('sql_error') or '-'}"
        )
        return _final(text, grounded=None)

    if result["row_count"] == 0:
        return _final("Sorgu sonuç döndürmedi: bu kriterlere uyan kayıt yok.", grounded=True)

    shown = {**result, "rows": result["rows"][: ctx.answer_rows]}
    try:
        text = await ctx.llm.answer(question, shown)
    except Exception:  # noqa: BLE001
        log.warning("answer generation failed; using template", exc_info=True)
        return _final(_template_answer(result), grounded=False)

    bad = ungrounded_numbers(text, shown, question, known=_known_numbers(ctx))
    if bad or not text:
        log.warning("answer contained ungrounded numbers %s; using template", bad)
        return _final(_template_answer(result), grounded=False)
    return _final(text, grounded=True)


# --- routing functions -----------------------------------------------------------------------


def after_route(state: AgentState) -> str:
    """Continue only if route did not already answer (refusals set final_answer)."""
    if state.get("final_answer") is None and state.get("intent") in ("read", "write"):
        return "explore_schema"
    return "end"


def after_execute(state: AgentState, max_attempts: int) -> str:
    if state.get("result") is not None:
        return "propose_action" if state.get("intent") == "write" else "answer"
    if state.get("attempts", 0) >= max_attempts:
        return "answer"  # gives up honestly
    return "fix_sql"


# --- helpers --------------------------------------------------------------------------------


def is_supported_write(question: str) -> bool:
    """Only escalation creation is supported; deletes/updates are refused up front."""
    q = question.casefold()
    return any(k in q for k in ESCALATION_KEYWORDS) and not _UNSUPPORTED_WRITE_RE.search(q)


def sql_question(state: AgentState) -> str:
    """What the SQL prompts see: write requests become 'find the affected orders'."""
    if state.get("intent") == "write":
        return WRITE_TARGETS_QUESTION.format(question=state["question"])
    return state["question"]


def _row_limit(state: AgentState, ctx: AgentContext) -> int:
    """Write plans fetch one row more than allowed, so an oversized plan is detectable."""
    if state.get("intent") == "write":
        return min(ctx.max_escalations + 1, 1000)
    return ctx.max_rows


def _final(text: str, grounded: bool | None) -> dict[str, Any]:
    return {"final_answer": text, "answer_grounded": grounded, "messages": [AIMessage(text)]}


def _join_error(bad: list[str], state: AgentState) -> str:
    keys = state.get("join_keys") or "\n".join(f"- {r}" for r in state.get("relationships", []))
    return (
        f"Invalid JOIN condition(s): {'; '.join(bad)}. These columns are not related. "
        f"Join only on these keys:\n{keys}"
    )


def _known_numbers(ctx: AgentContext) -> list[float]:
    """Numbers the answer model saw in its prompt and may repeat."""
    known = [float(y) for y in DATASET_YEARS]
    if ctx.reference_date:
        ref = ctx.reference_date
        known += [float(ref.year), float(ref.month), float(ref.day)]
    return known


def _normalise_table(name: str, available: set[str]) -> str | None:
    """Map 'orders' or 'OLIST.ORDERS' to 'olist.orders'; None if unknown."""
    wanted = name.strip().strip('"').lower()
    if wanted in available:
        return wanted
    matches = [t for t in available if t.split(".", 1)[1] == wanted]
    return matches[0] if len(matches) == 1 else None


def _template_answer(result: dict[str, Any]) -> str:
    """Deterministic answer when the LLM's text can't be trusted."""
    rows, cols = result["rows"], result["columns"]
    if result["row_count"] == 1 and len(cols) <= 4:
        pairs = ", ".join(f"{c} = {v}" for c, v in zip(cols, rows[0], strict=True))
        return f"Sonuç: {pairs}."
    more = " (sonuç kısaltıldı)" if result.get("truncated") else ""
    return f"Sorgu {result['row_count']} satır döndürdü{more}. Ayrıntılar aşağıdaki tabloda."
