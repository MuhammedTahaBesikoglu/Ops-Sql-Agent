"""Graph nodes (spec §9). Each node is a small async function over state + runtime context."""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.runtime import Runtime

from ops_sql_agent.agent.context import AgentContext, ToolCallError
from ops_sql_agent.agent.grounding import ungrounded_numbers
from ops_sql_agent.agent.prompts import build_schema_context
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
    "Bu bir yazma/aksiyon isteği. Bu sürümde agent sadece okuma yapabiliyor; onaylı "
    "eskalasyon kaydı açma bir sonraki aşamada eklenecek."
)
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
        "sql": None,
        "sql_error": None,
        "attempts": 0,
        "result": None,
        "pending_action": None,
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
    """Pick relevant tables (LLM + deterministic join closure) and describe them via MCP."""
    ctx = runtime.context
    question = state["question"]
    available = await ctx.db.list_tables()
    names = {t["table"] for t in available}
    definitions = await ctx.db.business_definitions()
    joins = parse_relationships(definitions.get("relationships", []))
    try:
        chosen = await ctx.llm.select_tables(question, available)
    except Exception:  # noqa: BLE001
        log.warning("table selection failed; using defaults", exc_info=True)
        chosen = []
    normalised = [t for t in (_normalise_table(c, names) for c in chosen) if t]
    tables = refine_selection(question, normalised, names, joins)
    if not tables:
        tables = [t for t in DEFAULT_TABLES if t in names]

    described = [await ctx.db.describe_table(t) for t in tables]
    join_keys = join_keys_text(tables, joins) or None
    return {
        "relevant_tables": tables,
        "relationships": definitions.get("relationships", []),
        "join_keys": join_keys,
        "schema_context": build_schema_context(described, definitions, join_keys=join_keys),
    }


async def generate_sql(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    """First SQL attempt."""
    ctx = runtime.context
    try:
        draft = await ctx.llm.generate_sql(
            state["question"], state["schema_context"] or "", ctx.reference_date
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
        result = await ctx.db.run_select(state["sql"] or "", ctx.max_rows)
    except ToolCallError as exc:
        return {"attempts": attempts, "sql_error": exc.message, "result": None}
    return {"attempts": attempts, "sql_error": None, "result": result}


async def fix_sql(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    """Ask the model to repair the SQL given the error message."""
    ctx = runtime.context
    try:
        draft = await ctx.llm.fix_sql(
            state["question"],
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
    return "explore_schema" if state.get("intent") == "read" else "end"


def after_execute(state: AgentState, max_attempts: int) -> str:
    if state.get("result") is not None:
        return "answer"
    if state.get("attempts", 0) >= max_attempts:
        return "answer"  # gives up honestly
    return "fix_sql"


# --- helpers --------------------------------------------------------------------------------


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
