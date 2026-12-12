"""Dependencies injected into graph nodes via LangGraph's runtime context.

Nodes only see these protocols, so tests can swap in scripted fakes for the LLM and the
database (MCP) without touching the graph.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import BaseModel, Field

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


class DatabasePort(Protocol):
    """What the agent needs from the MCP database server."""

    async def list_tables(self) -> list[dict[str, Any]]: ...
    async def describe_table(self, table: str) -> dict[str, Any]: ...
    async def business_definitions(self) -> dict[str, Any]: ...
    async def run_select(self, sql: str, max_rows: int) -> dict[str, Any]: ...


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


@dataclass(frozen=True)
class AgentContext:
    """Runtime context passed as `graph.ainvoke(..., context=AgentContext(...))`."""

    llm: AgentLLM
    db: DatabasePort
    reference_date: dt.date
    max_rows: int = 200
    answer_rows: int = 30
    """How many result rows the answer prompt sees."""
