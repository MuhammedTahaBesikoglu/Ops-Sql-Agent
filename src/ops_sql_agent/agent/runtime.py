"""Wiring: settings + MCP session + LLM -> a runnable agent."""

from __future__ import annotations

import datetime as dt
import time
import uuid
from dataclasses import dataclass
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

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
    """Outcome of one invocation, with the bits the CLI/API show."""

    state: dict[str, Any]
    seconds: float
    thread_id: str = ""
    approval_request: dict[str, Any] | None = None
    """Set when the run paused for human approval (the `interrupt()` payload)."""

    @property
    def answer(self) -> str:
        return self.state.get("final_answer") or ""

    @property
    def awaiting_approval(self) -> bool:
        return self.approval_request is not None


class Agent:
    """A compiled graph plus its runtime context."""

    def __init__(
        self,
        llm: AgentLLM,
        db: DatabasePort,
        reference_date: dt.date,
        settings: Settings,
        checkpointer: BaseCheckpointSaver | None = None,
        graph: CompiledStateGraph | None = None,
    ) -> None:
        """`graph` lets callers share one compiled graph (e.g. the API, one Agent per request)."""
        self.context = AgentContext(
            llm=llm,
            db=db,
            reference_date=reference_date,
            max_rows=settings.max_rows,
            max_escalations=settings.max_escalations,
        )
        self.graph: CompiledStateGraph = graph or build_graph(
            checkpointer=checkpointer, max_attempts=settings.max_sql_attempts
        )

    async def ask(
        self, question: str, thread_id: str | None = None, config: dict[str, Any] | None = None
    ) -> AgentRun:
        """Run one question through the graph (may stop at an approval request)."""
        return await self._run({"question": question}, thread_id or str(uuid.uuid4()), config)

    async def resume(
        self,
        thread_id: str,
        decision: dict[str, Any],
        config: dict[str, Any] | None = None,
    ) -> AgentRun:
        """Answer a pending approval request: {"approved": bool, "approved_by": str, "note"?}.

        Raises LookupError if the thread has nothing to approve. An invalid decision raises
        pydantic.ValidationError and leaves the request pending.
        """
        if await self.pending(thread_id) is None:
            raise LookupError(f"Thread {thread_id!r} has no pending approval request.")
        return await self._run(Command(resume=decision), thread_id, config)

    async def pending(self, thread_id: str) -> dict[str, Any] | None:
        """The approval request a thread is waiting on, if any (read from the checkpointer)."""
        snapshot = await self.graph.aget_state({"configurable": {"thread_id": thread_id}})
        return _approval_request(snapshot.interrupts)

    async def thread_state(self, thread_id: str) -> dict[str, Any] | None:
        """The checkpointed state of a thread, or None if the thread is unknown."""
        snapshot = await self.graph.aget_state({"configurable": {"thread_id": thread_id}})
        return dict(snapshot.values) if snapshot.values else None

    async def _run(
        self, payload: dict[str, Any] | Command, thread_id: str, config: dict[str, Any] | None
    ) -> AgentRun:
        run_config: dict[str, Any] = dict(config or {})
        run_config.setdefault("configurable", {})["thread_id"] = thread_id
        started = time.perf_counter()
        state = await self.graph.ainvoke(payload, config=run_config, context=self.context)
        seconds = time.perf_counter() - started
        interrupts = state.get("__interrupt__", ())
        return AgentRun(
            state={k: v for k, v in state.items() if k != "__interrupt__"},
            seconds=seconds,
            thread_id=thread_id,
            approval_request=_approval_request(interrupts),
        )


def _approval_request(interrupts: Any) -> dict[str, Any] | None:
    """The approval payload among LangGraph `Interrupt`s, if any."""
    for item in interrupts or ():
        value = getattr(item, "value", None)
        if isinstance(value, dict) and value.get("type") == "approval_request":
            return value
    return None
