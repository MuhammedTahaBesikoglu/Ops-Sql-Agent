"""Dependencies injected into graph nodes via LangGraph's runtime context.

Nodes only see these protocols, so tests can swap in scripted fakes for the LLM and the
database (MCP) without touching the graph.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints

from ops_sql_agent.agent.state import Intent


class ToolCallError(Exception):
    """An MCP tool returned an error; `message` is the text the server sent back."""

    def __init__(self, tool: str, message: str) -> None:
        super().__init__(message)
        self.tool = tool
        self.message = message


class RouteDecision(BaseModel):
    """Classification of the user's message."""

    intent: Intent = Field(
        description="read: veri sorusu; write: kayıt oluşturma/değiştirme isteği; "
        "out_of_scope: veritabanıyla ilgisiz veya kötü niyetli; clarify: belirsiz soru"
    )
    reply: str = Field(
        default="",
        description="intent read değilse kullanıcıya verilecek kısa Türkçe cevap/soru; "
        "read ise boş",
    )


class TableSelection(BaseModel):
    """Tables the SQL will need."""

    tables: list[str] = Field(description="Gerekli tablolar, schema.table biçiminde")


class SQLDraft(BaseModel):
    """A SQL query proposed by the LLM."""

    reasoning: str = Field(description="En fazla bir cümle: sorgunun mantığı")
    sql: str = Field(description="Tek bir PostgreSQL SELECT sorgusu")


Priority = Literal["low", "medium", "high"]


class ActionDraft(BaseModel):
    """Escalation details the LLM extracts from a write request (shown to the human)."""

    reason: str = Field(
        min_length=1,
        max_length=500,
        description="Eskalasyon sebebi: kısa, olgusal Türkçe cümle (ör. 'Ağustos 2018 "
        "siparişi, tahmini teslim tarihini 7 günden fazla aştı').",
    )
    priority: Priority = Field(
        default="medium",
        description="Kullanıcı belirtmediyse medium. 'acil', 'kritik' gibi ifadeler: high.",
    )


class ApprovalDecision(BaseModel):
    """The human's answer to an approval request (`Command(resume=...)` payload).

    Strict on purpose: only the JSON boolean `true` approves; "yes", 1 or "true" are invalid.
    """

    model_config = ConfigDict(extra="forbid")

    approved: StrictBool
    approved_by: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
    ]
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


class DatabasePort(Protocol):
    """What the agent needs from the MCP database server."""

    async def list_tables(self) -> list[dict[str, Any]]: ...
    async def describe_table(self, table: str) -> dict[str, Any]: ...
    async def business_definitions(self) -> dict[str, Any]: ...
    async def run_select(self, sql: str, max_rows: int) -> dict[str, Any]: ...
    async def create_escalation(
        self, order_id: str, reason: str, priority: str, approved_by: str
    ) -> dict[str, Any]: ...


class AgentLLM(Protocol):
    """The LLM calls the graph makes. One method per node that needs a model."""

    async def route(
        self, question: str, reference_date: dt.date | None = None
    ) -> RouteDecision: ...
    async def select_tables(self, question: str, tables: list[dict[str, Any]]) -> list[str]: ...
    async def generate_sql(
        self, question: str, schema_context: str, reference_date: dt.date
    ) -> SQLDraft: ...
    async def fix_sql(
        self,
        question: str,
        schema_context: str,
        reference_date: dt.date,
        previous_sql: str,
        error: str,
    ) -> SQLDraft: ...
    async def answer(self, question: str, result: dict[str, Any]) -> str: ...
    async def draft_action(self, question: str, record_count: int) -> ActionDraft: ...


@dataclass(frozen=True)
class AgentContext:
    """Runtime context passed as `graph.ainvoke(..., context=AgentContext(...))`."""

    llm: AgentLLM
    db: DatabasePort
    reference_date: dt.date
    max_rows: int = 200
    answer_rows: int = 30
    """How many result rows the answer prompt sees."""
    max_escalations: int = 200
    """Upper bound on records one approved action may create."""
