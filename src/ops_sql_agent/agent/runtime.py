"""Wiring: settings + MCP session + LLM -> a runnable agent."""

from __future__ import annotations

import datetime as dt
import time
import uuid
from dataclasses import dataclass
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph

from ops_sql_agent.agent.context import AgentContext, AgentLLM, DatabasePort
from ops_sql_agent.agent.graph import build_graph
from ops_sql_agent.config import Settings

REFERENCE_DATE_SQL = (
    "SELECT max(order_purchase_timestamp)::date AS reference_date FROM olist.orders"
)


async def resolve_reference_date(db: DatabasePort, settings: Settings) -> dt.date:
    """REFERENCE_DATE from settings, else the latest order date in the data (spec §5)."""
    if settings.reference_date:
        return settings.reference_date
    result = await db.run_select(REFERENCE_DATE_SQL, 1)
    return dt.date.fromisoformat(result["rows"][0][0])


@dataclass
class AgentRun:
    """Outcome of one question, with the bits the CLI/API show."""

    state: dict[str, Any]
    seconds: float

    @property
    def answer(self) -> str:
        return self.state.get("final_answer") or ""


class Agent:
    """A compiled graph plus its runtime context."""

    def __init__(
        self,
        llm: AgentLLM,
        db: DatabasePort,
        reference_date: dt.date,
        settings: Settings,
        checkpointer: BaseCheckpointSaver | None = None,
    ) -> None:
        self.context = AgentContext(
            llm=llm, db=db, reference_date=reference_date, max_rows=settings.max_rows
        )
        self.graph: CompiledStateGraph = build_graph(
            checkpointer=checkpointer, max_attempts=settings.max_sql_attempts
        )

    async def ask(
        self, question: str, thread_id: str | None = None, config: dict[str, Any] | None = None
    ) -> AgentRun:
        """Run one question through the graph."""
        run_config: dict[str, Any] = dict(config or {})
        run_config.setdefault("configurable", {})["thread_id"] = thread_id or str(uuid.uuid4())
        started = time.perf_counter()
        state = await self.graph.ainvoke(
            {"question": question}, config=run_config, context=self.context
        )
        return AgentRun(state=state, seconds=time.perf_counter() - started)
