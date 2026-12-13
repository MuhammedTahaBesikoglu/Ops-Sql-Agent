"""Graph state (spec §9) plus a few bookkeeping fields."""

from __future__ import annotations

from typing import Annotated, Any, Literal, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages

Intent = Literal["read", "write", "out_of_scope", "clarify"]


class AgentState(TypedDict, total=False):
    """State carried through the graph for one question (fields reset per question)."""

    messages: Annotated[list[AnyMessage], add_messages]
    question: str
    intent: Intent | None
    relevant_tables: list[str]
    schema_context: str | None
    """Compact schema + business definitions text fed to the SQL prompts."""
    join_keys: str | None
    """Known JOIN conditions among relevant_tables (from the semantic layer)."""
    relationships: list[str]
    examples: list[dict[str, Any]]
    """Few-shot examples shown to the SQL prompts: question, sql, note, tables, similarity."""
    sql: str | None
    sql_error: str | None
    attempts: int
    result: dict[str, Any] | None
    """run_select output: sql, columns, rows, row_count, truncated, limit."""
    pending_action: dict[str, Any] | None
    """Write plan awaiting human approval: order_ids, count, reason, priority, sql."""
    approval: dict[str, Any] | None
    """The human's decision (ApprovalDecision as a dict), kept in the checkpoint as a record."""
    write_result: dict[str, Any] | None
    """What create_escalations did: created ids, skipped order_ids, error."""
    final_answer: str | None
    answer_grounded: bool | None
    """False if the LLM answer contained numbers not found in the result (fallback used)."""
