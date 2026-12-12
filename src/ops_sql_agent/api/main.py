"""FastAPI app (spec §10).

    uv run uvicorn ops_sql_agent.api.main:app --port 8000

Needs the MCP server running over streamable HTTP (MCP_SERVER_URL), the Postgres checkpointer
role (AGENT_STATE_PASSWORD) and the LLM. There is no authentication: bind to localhost only
(docker-compose does). `reviewer` in a decision is self-declared.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from functools import partial

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from ops_sql_agent.agent.checkpoint import postgres_checkpointer
from ops_sql_agent.agent.llm import LangChainAgentLLM, build_chat_model
from ops_sql_agent.agent.mcp_client import MCPDatabase
from ops_sql_agent.agent.runtime import resolve_reference_date
from ops_sql_agent.api.health import check_checkpointer, check_llm
from ops_sql_agent.api.schemas import (
    ChatRequest,
    ChatResponse,
    DecisionRequest,
    HealthResponse,
    ThreadHistory,
)
from ops_sql_agent.api.service import AgentService
from ops_sql_agent.config import Settings, get_settings
from ops_sql_agent.observability import Tracing

log = logging.getLogger(__name__)

ServiceFactory = Callable[[], AbstractAsyncContextManager[AgentService]]
STARTUP_ATTEMPTS = 10
STARTUP_DELAY_SECONDS = 2.0


@asynccontextmanager
async def production_service(settings: Settings | None = None) -> AsyncIterator[AgentService]:
    """Real dependencies: LLM from LLM_MODEL, MCP over HTTP, Postgres checkpointer, Langfuse."""
    settings = settings or get_settings()
    tracing = Tracing.from_settings(settings)

    def db_factory() -> AbstractAsyncContextManager[MCPDatabase]:
        return MCPDatabase.connect(settings.mcp_server_url, timeout_seconds=60, tracing=tracing)

    try:
        reference_date = await _with_retries(
            "MCP server", lambda: _reference_date(db_factory, settings)
        )
        with postgres_checkpointer(settings) as saver:
            yield AgentService(
                llm=LangChainAgentLLM(build_chat_model(settings)),
                db_factory=db_factory,
                checkpointer=saver,
                settings=settings,
                reference_date=reference_date,
                extra_checks={
                    "checkpointer": partial(check_checkpointer, saver),
                    "llm": partial(check_llm, settings),
                },
                tracing=tracing,
            )
    finally:
        tracing.shutdown()


def create_app(service_factory: ServiceFactory = production_service) -> FastAPI:
    """Build the app; tests pass a factory with fake dependencies."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with service_factory() as service:
            app.state.service = service
            yield

    app = FastAPI(
        title="ops-sql-agent",
        description="Türkçe soru → SQL → cevap; yazma işlemleri insan onaylı.",
        lifespan=lifespan,
    )

    def service(request: Request) -> AgentService:
        return request.app.state.service

    @app.post("/chat", response_model=ChatResponse)
    async def chat(body: ChatRequest, request: Request) -> ChatResponse:
        try:
            return await service(request).chat(body.message, thread_id=body.thread_id)
        except Exception as exc:
            log.exception("chat failed")
            raise HTTPException(500, f"Agent çalışırken hata oluştu: {type(exc).__name__}") from exc

    @app.post("/chat/{thread_id}/decision", response_model=ChatResponse)
    async def decision(thread_id: str, body: DecisionRequest, request: Request) -> ChatResponse:
        payload = {"approved": body.decision == "approve", "approved_by": body.reviewer}
        if body.comment:
            payload["note"] = body.comment
        try:
            return await service(request).decide(thread_id, payload)
        except LookupError as exc:
            raise HTTPException(404, "Bu thread için bekleyen onay yok.") from exc
        except ValidationError as exc:
            raise HTTPException(422, f"Geçersiz karar: {exc.errors()}") from exc

    @app.get("/threads/{thread_id}", response_model=ThreadHistory)
    async def thread(thread_id: str, request: Request) -> ThreadHistory:
        history = await service(request).history(thread_id)
        if history is None:
            raise HTTPException(404, "Thread bulunamadı.")
        return history

    @app.get("/health", response_model=HealthResponse)
    async def health(request: Request) -> JSONResponse:
        result = await service(request).health()
        code = 200 if result.status == "ok" else 503
        return JSONResponse(result.model_dump(), status_code=code)

    return app


async def _reference_date(
    db_factory: Callable[[], AbstractAsyncContextManager[MCPDatabase]], settings: Settings
) -> dt.date:
    async with db_factory() as db:
        return await resolve_reference_date(db, settings)


async def _with_retries[T](what: str, func: Callable[[], Awaitable[T]]) -> T:
    """Docker start order is not readiness: retry a dependency for a short while."""
    for attempt in range(1, STARTUP_ATTEMPTS + 1):
        try:
            return await func()
        except Exception:  # noqa: BLE001
            if attempt == STARTUP_ATTEMPTS:
                raise
            log.warning("%s not ready (attempt %d); retrying", what, attempt)
            await asyncio.sleep(STARTUP_DELAY_SECONDS)
    raise AssertionError("unreachable")


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
app = create_app()
