"""Langfuse tracing (spec §11), Python SDK v5.

One agent run (a question, or the answer to an approval request) is one trace:

    trace "ops-sql-agent.ask"  (session = thread_id, tags e.g. ["api"])
    ├── LangGraph nodes, LLM generations (tokens, cost)  <- LangChain CallbackHandler
    └── tool spans "mcp.<tool>" with arguments and result <- MCPDatabase.call

Tracing is optional: without LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY the app runs untraced
and logs one warning. The disabled path never imports or touches the Langfuse client.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from ops_sql_agent.config import Settings

if TYPE_CHECKING:
    from langfuse import Langfuse

log = logging.getLogger(__name__)

TRACE_PREFIX = "ops-sql-agent"
MAX_TRACED_ROWS = 50
"""Rows of a query result copied into a tool span; the rest is summarised by row_count."""

_in_run: ContextVar[bool] = ContextVar("ops_sql_agent_in_traced_run", default=False)


def eval_run_tag(day: dt.date | None = None) -> str:
    """Tag that separates eval runs from real traffic (spec §11): `eval-run-<date>`."""
    return f"eval-run-{(day or dt.date.today()).isoformat()}"


class Observation:
    """Handle to one open span; a no-op when tracing is disabled."""

    def __init__(self, span: Any | None = None) -> None:
        self._span = span

    @property
    def trace_id(self) -> str | None:
        return getattr(self._span, "trace_id", None)

    def update(self, **fields: Any) -> None:
        """Set output/metadata/level on the span (Langfuse `update` keywords)."""
        if self._span is not None:
            self._span.update(**fields)


class RunTrace(Observation):
    """The root span of one agent run plus the LangChain callbacks that nest under it."""

    def __init__(self, span: Any | None = None, callbacks: Sequence[Any] = ()) -> None:
        super().__init__(span)
        self.callbacks: list[Any] = list(callbacks)

    def config(self) -> dict[str, Any]:
        """Extra LangGraph run config (`callbacks`) for this run; empty when disabled."""
        return {"callbacks": list(self.callbacks)} if self.callbacks else {}


class Tracing:
    """Creates traces and spans, or does nothing when no Langfuse client is configured."""

    def __init__(self, client: Langfuse | None = None, public_key: str | None = None) -> None:
        """`public_key` picks this client for the LangChain handler (several may be registered)."""
        self._client = client
        self._public_key = public_key

    @classmethod
    def disabled(cls) -> Tracing:
        return cls(None)

    @classmethod
    def from_settings(cls, settings: Settings, **client_options: Any) -> Tracing:
        """Langfuse client from LANGFUSE_* settings; disabled (with a warning) without keys.

        `client_options` go to `Langfuse(...)` (tests pass an in-memory `span_exporter`).
        """
        if not settings.langfuse_enabled or settings.langfuse_secret_key is None:
            log.warning(
                "Langfuse keys not set (LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY); "
                "tracing is disabled."
            )
            return cls.disabled()
        from langfuse import Langfuse

        client = Langfuse(
            public_key=settings.langfuse_public_key,
            secret_key=settings.langfuse_secret_key.get_secret_value(),
            base_url=settings.langfuse_host,
            **client_options,
        )
        log.info("Langfuse tracing enabled (%s)", settings.langfuse_host or "default host")
        return cls(client, settings.langfuse_public_key)

    @property
    def enabled(self) -> bool:
        return self._client is not None

    @contextmanager
    def run(
        self,
        name: str,
        *,
        session_id: str,
        input: Any = None,
        tags: Sequence[str] = (),
        metadata: dict[str, Any] | None = None,
    ) -> Iterator[RunTrace]:
        """Open the trace of one agent run; pass `RunTrace.config()` to the graph call."""
        if self._client is None:
            yield RunTrace()
            return
        from langfuse import propagate_attributes
        from langfuse.langchain import CallbackHandler

        trace_name = f"{TRACE_PREFIX}.{name}"
        with (
            self._client.start_as_current_observation(
                as_type="agent", name=trace_name, input=input, metadata=metadata
            ) as span,
            propagate_attributes(session_id=session_id, tags=list(tags), trace_name=trace_name),
        ):
            token = _in_run.set(True)
            try:
                yield RunTrace(span, [CallbackHandler(public_key=self._public_key)])
            finally:
                _in_run.reset(token)

    @contextmanager
    def tool(self, name: str, arguments: dict[str, Any]) -> Iterator[Observation]:
        """Span for one MCP tool call inside a traced run.

        Calls outside a run (health checks every few seconds, the startup reference-date query)
        are not traced, so they do not flood Langfuse with one-span traces.
        """
        if self._client is None or not _in_run.get():
            yield Observation()
            return
        with self._client.start_as_current_observation(
            as_type="tool",
            name=f"mcp.{name}",
            input=arguments,
            metadata={"langgraph_node": current_graph_node()},
        ) as span:
            yield Observation(span)

    def flush(self) -> None:
        """Send queued events now (short-lived processes such as the CLI)."""
        if self._client is not None:
            self._client.flush()

    def shutdown(self) -> None:
        """Flush and stop the background exporter."""
        if self._client is not None:
            self._client.shutdown()


def current_graph_node() -> str | None:
    """Name of the LangGraph node running now, if any.

    Tool spans are children of the run's root span, not of the node span (the LangChain
    callback does not put its spans into the node's OpenTelemetry context); this metadata
    ties each tool call to its node.
    """
    from langgraph.config import get_config

    try:
        return get_config().get("metadata", {}).get("langgraph_node")
    except RuntimeError:  # not inside a graph run
        return None


def tool_output(result: dict[str, Any]) -> dict[str, Any]:
    """A tool result for a span: query results keep at most MAX_TRACED_ROWS rows."""
    rows = result.get("rows")
    if not isinstance(rows, list) or len(rows) <= MAX_TRACED_ROWS:
        return result
    return {**result, "rows": rows[:MAX_TRACED_ROWS], "rows_in_trace": MAX_TRACED_ROWS}
