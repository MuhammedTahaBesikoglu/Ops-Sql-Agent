"""The API's use cases, independent of HTTP: chat, decide, history, health.

Each request opens its own short MCP session (cheap over streamable HTTP, and it survives an
MCP server restart); the compiled graph, the LLM and the Postgres checkpointer are shared.
Requests on the same thread are serialised, so two clicks cannot resume one approval twice.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.base import BaseCheckpointSaver

from ops_sql_agent.agent.context import AgentLLM, DatabasePort
from ops_sql_agent.agent.graph import build_graph
from ops_sql_agent.agent.runtime import Agent, AgentRun
from ops_sql_agent.api.schemas import (
    ApprovalRequest,
    ChatResponse,
    Check,
    HealthResponse,
    HistoryMessage,
    QueryResult,
    ThreadHistory,
)
from ops_sql_agent.config import Settings
from ops_sql_agent.observability import Tracing

log = logging.getLogger(__name__)

DatabaseFactory = Callable[[], AbstractAsyncContextManager[DatabasePort]]
HealthCheck = Callable[[], Awaitable[Check]]
HEALTH_SQL = "SELECT 1 AS ok"


class AgentService:
    """Runs the agent for API requests."""

    def __init__(
        self,
        *,
        llm: AgentLLM,
        db_factory: DatabaseFactory,
        checkpointer: BaseCheckpointSaver,
        settings: Settings,
        reference_date: dt.date,
        extra_checks: dict[str, HealthCheck] | None = None,
        tracing: Tracing | None = None,
    ) -> None:
        """`tracing` must be the same object `db_factory` gives its MCP sessions."""
        self._tracing = tracing or Tracing.disabled()
        self._llm = llm
        self._db_factory = db_factory
        self._settings = settings
        self._reference_date = reference_date
        self._graph = build_graph(checkpointer=checkpointer, max_attempts=settings.max_sql_attempts)
        self._extra_checks = extra_checks or {}
        self._locks: dict[str, asyncio.Lock] = {}

    # --- use cases -------------------------------------------------------------------------

    async def chat(self, message: str, thread_id: str | None = None) -> ChatResponse:
        thread_id = thread_id or str(uuid.uuid4())
        async with self._thread_lock(thread_id), self._agent() as agent:
            run = await agent.ask(message, thread_id=thread_id)
        return to_response(run)

    async def decide(self, thread_id: str, decision: dict[str, Any]) -> ChatResponse:
        """Resume a pending approval. LookupError if none; ValidationError if invalid."""
        async with self._thread_lock(thread_id), self._agent() as agent:
            run = await agent.resume(thread_id, decision)
        return to_response(run)

    async def history(self, thread_id: str) -> ThreadHistory | None:
        agent = self._state_reader()
        state = await agent.thread_state(thread_id)
        if state is None:
            return None
        pending = await agent.pending(thread_id)
        return ThreadHistory(
            thread_id=thread_id,
            messages=[m for m in map(_history_message, state.get("messages", [])) if m],
            pending_approval=ApprovalRequest(**pending) if pending else None,
        )

    async def health(self) -> HealthResponse:
        checks: dict[str, Check] = {}
        try:
            async with self._db_factory() as db:
                tables = await db.list_tables()
                checks["mcp"] = Check(ok=True, detail=f"{len(tables)} tablo")
                await db.run_select(HEALTH_SQL, 1)
                checks["db"] = Check(ok=True, detail="agent_reader ile SELECT 1 (MCP üzerinden)")
        except Exception as exc:  # noqa: BLE001 - health reports, never raises
            checks.setdefault("mcp", Check(ok=False, detail=_short(exc)))
            checks.setdefault("db", Check(ok=False, detail="MCP üzerinden kontrol edilemedi"))
        for name, check in self._extra_checks.items():
            try:
                checks[name] = await check()
            except Exception as exc:  # noqa: BLE001
                checks[name] = Check(ok=False, detail=_short(exc))
        status = "ok" if all(c.ok for c in checks.values()) else "degraded"
        return HealthResponse(status=status, checks=checks)

    # --- helpers ---------------------------------------------------------------------------

    @asynccontextmanager
    async def _agent(self) -> AsyncIterator[Agent]:
        async with self._db_factory() as db:
            yield Agent(
                llm=self._llm,
                db=db,
                reference_date=self._reference_date,
                settings=self._settings,
                graph=self._graph,
                tracing=self._tracing,
                trace_tags=["api"],
            )

    def _state_reader(self) -> Agent:
        """An Agent for reading checkpoints only (no database session needed)."""
        return Agent(
            llm=self._llm,
            db=_NoDatabase(),
            reference_date=self._reference_date,
            settings=self._settings,
            graph=self._graph,
        )

    def _thread_lock(self, thread_id: str) -> asyncio.Lock:
        """One lock per thread, kept for the process lifetime (a few hundred bytes each).

        Never deleted: dropping a lock while another request waits on it would let a third
        request create a fresh lock and run concurrently on the same thread.
        """
        return self._locks.setdefault(thread_id, asyncio.Lock())


def to_response(run: AgentRun) -> ChatResponse:
    """AgentRun -> API response."""
    state = run.state
    result = state.get("result")
    return ChatResponse(
        thread_id=run.thread_id,
        status="pending_approval" if run.awaiting_approval else "answered",
        answer=state.get("final_answer"),
        intent=state.get("intent"),
        sql=(result or {}).get("sql") or state.get("sql"),
        result=QueryResult(**{k: result[k] for k in QueryResult.model_fields}) if result else None,
        attempts=state.get("attempts", 0),
        seconds=round(run.seconds, 2),
        answer_grounded=state.get("answer_grounded"),
        sql_error=state.get("sql_error"),
        pending_approval=ApprovalRequest(**run.approval_request) if run.approval_request else None,
        write_result=state.get("write_result"),
    )


def _history_message(message: Any) -> HistoryMessage | None:
    if isinstance(message, HumanMessage):
        return HistoryMessage(role="user", content=str(message.content))
    if isinstance(message, AIMessage):
        return HistoryMessage(role="assistant", content=str(message.content))
    return None


def _short(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"[:300]


class _NoDatabase:
    """Placeholder DatabasePort for state reads; any call is a programming error."""

    def __getattr__(self, name: str) -> Any:
        raise RuntimeError(f"no database session for {name!r}")
