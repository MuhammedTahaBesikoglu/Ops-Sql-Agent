"""Scripted fakes for the agent's LLM and database ports."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Any

from ops_sql_agent.agent.context import RouteDecision, SQLDraft, ToolCallError

TABLES = [
    {"table": "olist.orders", "description": "Siparişler", "row_count_estimate": 99441},
    {"table": "olist.customers", "description": "Müşteriler", "row_count_estimate": 99441},
]


@dataclass
class FakeLLM:
    """Returns pre-scripted outputs and records every call."""

    intent: str = "read"
    reply: str = ""
    tables: list[str] = field(default_factory=lambda: ["olist.orders"])
    sqls: list[str] = field(default_factory=lambda: ["SELECT count(*) AS n FROM olist.orders"])
    answer_text: str = "Toplam 99441 sipariş var."
    fail_route: bool = False
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    async def route(self, question: str, reference_date: dt.date | None = None) -> RouteDecision:
        self.calls.append(("route", {"question": question}))
        if self.fail_route:
            raise ValueError("model returned garbage")
        return RouteDecision(intent=self.intent, reply=self.reply)

    async def select_tables(self, question: str, tables: list[dict[str, Any]]) -> list[str]:
        self.calls.append(("select_tables", {"tables": [t["table"] for t in tables]}))
        return self.tables

    async def generate_sql(self, question: str, schema_context: str, reference_date: dt.date):
        self.calls.append(("generate_sql", {"schema_context": schema_context}))
        return SQLDraft(reasoning="-", sql=self.sqls[0])

    async def fix_sql(self, question, schema_context, reference_date, previous_sql, error):
        n = sum(1 for name, _ in self.calls if name == "fix_sql") + 1
        self.calls.append(("fix_sql", {"previous_sql": previous_sql, "error": error}))
        return SQLDraft(reasoning="-", sql=self.sqls[min(n, len(self.sqls) - 1)])

    async def answer(self, question: str, result: dict[str, Any]) -> str:
        self.calls.append(("answer", {"result": result}))
        return self.answer_text

    def called(self, name: str) -> int:
        return sum(1 for n, _ in self.calls if n == name)


@dataclass
class FakeDB:
    """In-memory DatabasePort. `results` maps SQL -> result dict or error message (str)."""

    results: dict[str, dict[str, Any] | str] = field(default_factory=dict)
    executed: list[str] = field(default_factory=list)
    tables: list[dict[str, Any]] = field(default_factory=lambda: TABLES)
    relationships: list[str] = field(default_factory=list)
    escalated: set[str] = field(default_factory=set)
    """order_ids that already have an escalation before the test starts."""
    created: list[dict[str, Any]] = field(default_factory=list)
    fail_create_after: int | None = None
    fail_escalation_check: bool = False
    examples: list[dict[str, Any]] | str = field(default_factory=list)
    """What similar_queries returns (a str = raise ToolCallError with it)."""
    example_calls: list[tuple[str, int]] = field(default_factory=list)

    async def list_tables(self) -> list[dict[str, Any]]:
        return self.tables

    async def similar_queries(self, question: str, k: int) -> list[dict[str, Any]]:
        self.example_calls.append((question, k))
        if isinstance(self.examples, str):
            raise ToolCallError("find_similar_queries", self.examples)
        return self.examples[:k]

    async def describe_table(self, table: str) -> dict[str, Any]:
        return {
            "table": table,
            "description": "desc",
            "grain": None,
            "primary_key": ["order_id"],
            "columns": [{"name": "order_id", "type": "text", "description": "id"}],
            "notes": [],
            "sample_rows": [],
        }

    async def business_definitions(self) -> dict[str, Any]:
        return {
            "business_definitions": {"gecikmis_siparis": {"description": "geç", "sql": "x > y"}},
            "synonyms": {},
            "relationships": self.relationships,
            "data_notes": [],
        }

    async def run_select(self, sql: str, max_rows: int) -> dict[str, Any]:
        if "FROM ops.escalations" in sql:
            return self._escalation_check(sql)
        self.executed.append(sql)
        outcome = self.results.get(sql, f'column "x" does not exist ({sql})')
        if isinstance(outcome, str):
            raise ToolCallError("run_select", outcome)
        return outcome

    async def create_escalation(
        self, order_id: str, reason: str, priority: str, approved_by: str
    ) -> dict[str, Any]:
        if self.fail_create_after is not None and len(self.created) >= self.fail_create_after:
            raise ToolCallError("create_escalation", "Database is unavailable right now")
        record = {
            "id": 100 + len(self.created),
            "order_id": order_id,
            "reason": reason,
            "priority": priority,
            "approved_by": approved_by,
        }
        self.created.append(record)
        return {**record, "status": "created"}

    def _escalation_check(self, sql: str) -> dict[str, Any]:
        """Answers the agent's 'which of these orders already have an escalation?' query."""
        if self.fail_escalation_check:
            raise ToolCallError("run_select", "statement timeout")
        wanted = set(re.findall(r"'([^']*)'", sql))
        have = self.escalated | {r["order_id"] for r in self.created}
        return result(["order_id"], [[o] for o in sorted(wanted & have)])


def result(columns: list[str], rows: list[list[Any]], truncated: bool = False) -> dict[str, Any]:
    return {
        "sql": "SELECT ...",
        "columns": columns,
        "rows": rows,
        "row_count": len(rows),
        "truncated": truncated,
        "limit": 200,
    }
