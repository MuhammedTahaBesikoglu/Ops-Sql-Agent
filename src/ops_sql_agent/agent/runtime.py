"""Wiring: settings + MCP session + LLM -> a runnable agent."""

from __future__ import annotations

import datetime as dt
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from ops_sql_agent.agent.context import AgentContext, AgentLLM, DatabasePort
from ops_sql_agent.agent.graph import build_graph
from ops_sql_agent.config import Settings
from ops_sql_agent.observability import Tracing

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
    trace_id: str | None = None
    """Langfuse trace id of this run (None when tracing is disabled)."""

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
        tracing: Tracing | None = None,
        trace_tags: Sequence[str] = (),
    ) -> None:
        """`graph` lets callers share one compiled graph (e.g. the API, one Agent per request).

        With `tracing`, every ask/resume is one Langfuse trace: session = thread_id, tagged
        with `trace_tags` (e.g. "api", "cli", `eval-run-<date>`).
        """
        self.tracing = tracing or Tracing.disabled()
        self.trace_tags = list(trace_tags)
        self.context = AgentContext(
            llm=llm,
            db=db,
            reference_date=reference_date,
            max_rows=settings.max_rows,
            max_escalations=settings.max_escalations,
            few_shot_k=settings.few_shot_k,
        )
        self.graph: CompiledStateGraph = graph or build_graph(
            checkpointer=checkpointer, max_attempts=settings.max_sql_attempts
        )

    async def ask(
        self, question: str, thread_id: str | None = None, config: dict[str, Any] | None = None
    ) -> AgentRun:
        """Run one question through the graph (may stop at an approval request)."""
        thread_id = thread_id or str(uuid.uuid4())
        payload = {"question": question}
        return await self._run(payload, thread_id, config, "ask", payload)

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
        return await self._run(
            Command(resume=decision), thread_id, config, "resume", {"decision": decision}
        )

    async def pending(self, thread_id: str) -> dict[str, Any] | None:
        """The approval request a thread is waiting on, if any (read from the checkpointer)."""
        snapshot = await self.graph.aget_state({"configurable": {"thread_id": thread_id}})
        return _approval_request(snapshot.interrupts)

    async def thread_state(self, thread_id: str) -> dict[str, Any] | None:
        """The checkpointed state of a thread, or None if the thread is unknown."""
        snapshot = await self.graph.aget_state({"configurable": {"thread_id": thread_id}})
        return dict(snapshot.values) if snapshot.values else None

    async def _run(
        self,
        payload: dict[str, Any] | Command,
        thread_id: str,
        config: dict[str, Any] | None,
        kind: str,
        trace_input: Any,
    ) -> AgentRun:
        run_config: dict[str, Any] = dict(config or {})
        run_config["configurable"] = {**run_config.get("configurable", {}), "thread_id": thread_id}
        with self.tracing.run(
            kind, session_id=thread_id, input=trace_input, tags=self.trace_tags
        ) as trace:
            callbacks = trace.config().get("callbacks", [])
            if callbacks:
                run_config["callbacks"] = [*run_config.get("callbacks", []), *callbacks]
            started = time.perf_counter()
            state = await self.graph.ainvoke(payload, config=run_config, context=self.context)
            seconds = time.perf_counter() - started
            run = AgentRun(
                state={k: v for k, v in state.items() if k != "__interrupt__"},
                seconds=seconds,
                thread_id=thread_id,
                approval_request=_approval_request(state.get("__interrupt__", ())),
                trace_id=trace.trace_id,
            )
            trace.update(output=trace_summary(run))
        return run


def trace_summary(run: AgentRun) -> dict[str, Any]:
    """What the root span shows as output: the outcome, not the whole state."""
    state = run.state
    result = state.get("result") or {}
    return {
        "status": "pending_approval" if run.awaiting_approval else "answered",
        "answer": state.get("final_answer"),
        "intent": state.get("intent"),
        "sql": result.get("sql") or state.get("sql"),
        "row_count": result.get("row_count"),
        "attempts": state.get("attempts", 0),
        "answer_grounded": state.get("answer_grounded"),
        "sql_error": state.get("sql_error"),
        "approval_request": run.approval_request,
        "write_result": state.get("write_result"),
    }


def _approval_request(interrupts: Any) -> dict[str, Any] | None:
    """The approval payload among LangGraph `Interrupt`s, if any."""
    for item in interrupts or ():
        value = getattr(item, "value", None)
        if isinstance(value, dict) and value.get("type") == "approval_request":
            return value
    return None
