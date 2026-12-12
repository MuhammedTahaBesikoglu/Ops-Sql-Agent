"""Langfuse tracing (spec §11), checked with an in-memory OpenTelemetry exporter.

The Langfuse v5 SDK exports OpenTelemetry spans; `span_exporter` replaces the HTTP exporter,
so these tests see exactly what would be sent, without a Langfuse server or network.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import uuid
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from ops_sql_agent.agent.context import ToolCallError
from ops_sql_agent.agent.mcp_client import MCPDatabase
from ops_sql_agent.agent.runtime import Agent
from ops_sql_agent.config import Settings
from ops_sql_agent.observability import MAX_TRACED_ROWS, Tracing, eval_run_tag, tool_output
from tests.agent_fakes import FakeDB, FakeLLM, result

REF = dt.date(2018, 10, 17)
COUNT_SQL = "SELECT count(*) AS n FROM olist.orders"
TARGETS = "SELECT DISTINCT o.order_id FROM olist.orders AS o WHERE o.x > 7"
WRITE_Q = "Ağustos 2018'de 7 günden fazla geciken siparişler için eskalasyon kaydı aç."

# DatabasePort method -> MCP tool name (the real server's names)
TOOL_METHODS = {
    "list_tables": "list_tables",
    "describe_table": "describe_table",
    "get_business_definitions": "business_definitions",
    "run_select": "run_select",
    "create_escalation": "create_escalation",
}


class FakeMCPClient:
    """Stands in for `mcp.Client`: answers `call_tool` from a FakeDB, shaped like MCP results."""

    def __init__(self, db: FakeDB) -> None:
        self.db = db

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> SimpleNamespace:
        try:
            out: Any = await getattr(self.db, TOOL_METHODS[name])(**arguments)
        except ToolCallError as exc:
            text = SimpleNamespace(text=f"Error executing tool {name}: {exc.message}")
            return SimpleNamespace(is_error=True, content=[text], structured_content=None)
        if name == "list_tables":
            out = {"tables": out}
        return SimpleNamespace(is_error=False, content=[], structured_content=out)


class Capture:
    """A Tracing wired to an in-memory exporter, plus helpers to read the spans."""

    def __init__(self) -> None:
        self.exporter = InMemorySpanExporter()
        self.settings = Settings(
            _env_file=None,
            # one Langfuse client is registered per public key: keep tests independent
            langfuse_public_key=f"pk-test-{uuid.uuid4()}",
            langfuse_secret_key="sk-test",  # noqa: S106 - dummy key, never sent
            langfuse_host="http://127.0.0.1:9",  # never contacted: spans go to the exporter
        )
        self.tracing = Tracing.from_settings(self.settings, span_exporter=self.exporter)

    def spans(self) -> list[ReadableSpan]:
        self.tracing.flush()
        return list(self.exporter.get_finished_spans())

    def named(self, name: str) -> list[ReadableSpan]:
        return [s for s in self.spans() if s.name == name]

    def agent(self, llm: FakeLLM, db: FakeDB, **kw: Any) -> Agent:
        return Agent(
            llm=llm,
            db=MCPDatabase(FakeMCPClient(db), self.tracing),  # type: ignore[arg-type]
            reference_date=REF,
            settings=self.settings,
            tracing=self.tracing,
            **kw,
        )


@pytest.fixture
def capture() -> Iterator[Capture]:
    cap = Capture()
    yield cap
    cap.tracing.shutdown()


def attr(span: ReadableSpan, key: str) -> Any:
    return (span.attributes or {}).get(key)


def trace_hex(span: ReadableSpan) -> str:
    return format(span.context.trace_id, "032x")


# --- disabled ---------------------------------------------------------------------------------


async def test_without_keys_tracing_is_disabled_and_the_agent_still_works(
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = Settings(_env_file=None)
    with caplog.at_level(logging.WARNING, logger="ops_sql_agent.observability"):
        tracing = Tracing.from_settings(settings)
    assert tracing.enabled is False
    assert "tracing is disabled" in caplog.text

    db = FakeDB(results={COUNT_SQL: result(["n"], [[99441]])})
    agent = Agent(
        llm=FakeLLM(sqls=[COUNT_SQL]),
        db=MCPDatabase(FakeMCPClient(db), tracing),  # type: ignore[arg-type]
        reference_date=REF,
        settings=settings,
        tracing=tracing,
    )
    run = await agent.ask("Kaç sipariş var?")
    assert run.answer == "Toplam 99441 sipariş var."
    assert run.trace_id is None


def test_disabled_tracing_adds_no_callbacks() -> None:
    with Tracing.disabled().run("ask", session_id="t") as trace:
        assert trace.config() == {}
        trace.update(output="ignored")  # no-op, no error


# --- one run = one trace ----------------------------------------------------------------------


async def test_read_question_is_one_trace_with_nodes_and_tool_calls(capture: Capture) -> None:
    db = FakeDB(results={COUNT_SQL: result(["n"], [[99441]])})
    agent = capture.agent(FakeLLM(sqls=[COUNT_SQL]), db, trace_tags=["test"])
    run = await agent.ask("Kaç sipariş var?", thread_id="thread-1")

    spans = capture.spans()
    assert run.trace_id is not None
    assert {trace_hex(s) for s in spans} == {run.trace_id}  # a single trace

    (root,) = [s for s in spans if s.parent is None]
    assert root.name == "ops-sql-agent.ask"
    assert attr(root, "langfuse.observation.type") == "agent"
    assert json.loads(attr(root, "langfuse.observation.input")) == {"question": "Kaç sipariş var?"}
    output = json.loads(attr(root, "langfuse.observation.output"))
    assert output["status"] == "answered"
    assert output["sql"] == "SELECT ..."  # the executed SQL as the server reports it

    for span in spans:  # trace attributes reach every observation
        assert attr(span, "session.id") == "thread-1"
        assert tuple(attr(span, "langfuse.trace.tags")) == ("test",)

    names = {s.name for s in spans}
    assert {"route", "explore_schema", "generate_sql", "execute_sql"} <= names
    assert {"mcp.list_tables", "mcp.get_business_definitions", "mcp.run_select"} <= names


async def test_tool_span_has_arguments_output_and_names_its_node(capture: Capture) -> None:
    db = FakeDB(results={COUNT_SQL: result(["n"], [[99441]])})
    await capture.agent(FakeLLM(sqls=[COUNT_SQL]), db).ask("Kaç sipariş var?")

    spans = capture.spans()
    (tool,) = [s for s in spans if s.name == "mcp.run_select"]
    assert attr(tool, "langfuse.observation.type") == "tool"
    assert json.loads(attr(tool, "langfuse.observation.input"))["sql"] == COUNT_SQL
    assert json.loads(attr(tool, "langfuse.observation.output"))["rows"] == [[99441]]
    assert attr(tool, "langfuse.observation.metadata.langgraph_node") == '"execute_sql"'
    (root,) = [s for s in spans if s.parent is None]
    assert tool.parent.span_id == root.context.span_id


async def test_failed_tool_call_is_an_error_span(capture: Capture) -> None:
    bad = "SELECT nope FROM olist.orders"
    db = FakeDB(results={bad: 'column "nope" does not exist', COUNT_SQL: result(["n"], [[1]])})
    await capture.agent(FakeLLM(sqls=[bad, COUNT_SQL]), db).ask("Kaç sipariş var?")

    failed, ok = capture.named("mcp.run_select")[0], capture.named("mcp.run_select")[1]
    assert attr(failed, "langfuse.observation.level") == "ERROR"
    assert "does not exist" in attr(failed, "langfuse.observation.status_message")
    assert attr(ok, "langfuse.observation.level") is None


async def test_approval_and_resume_are_two_traces_in_one_session(capture: Capture) -> None:
    db = FakeDB(results={TARGETS: result(["order_id"], [["o1"], ["o2"]])})
    agent = capture.agent(FakeLLM(intent="write", sqls=[TARGETS]), db, checkpointer=InMemorySaver())
    asked = await agent.ask(WRITE_Q, thread_id="hitl-1")
    assert asked.awaiting_approval
    done = await agent.resume("hitl-1", {"approved": True, "approved_by": "ayse"})
    assert done.trace_id != asked.trace_id

    roots = {s.name: s for s in capture.spans() if s.parent is None}
    assert set(roots) == {"ops-sql-agent.ask", "ops-sql-agent.resume"}
    assert {attr(r, "session.id") for r in roots.values()} == {"hitl-1"}
    paused = json.loads(attr(roots["ops-sql-agent.ask"], "langfuse.observation.output"))
    assert paused["status"] == "pending_approval"
    # the interrupt is control flow, not a failure
    assert all(attr(s, "langfuse.observation.level") != "ERROR" for s in capture.spans())
    assert len(capture.named("mcp.create_escalation")) == 2


async def test_tool_calls_outside_a_run_are_not_traced(capture: Capture) -> None:
    db = MCPDatabase(FakeMCPClient(FakeDB()), capture.tracing)  # type: ignore[arg-type]
    await db.list_tables()  # e.g. /health or the startup reference-date query
    assert capture.spans() == []


async def test_llm_calls_become_generations_with_token_usage(capture: Capture) -> None:
    model = GenericFakeChatModel(
        messages=iter(
            [
                AIMessage(
                    content="Merhaba",
                    usage_metadata={"input_tokens": 12, "output_tokens": 3, "total_tokens": 15},
                )
            ]
        )
    )
    with capture.tracing.run("ask", session_id="gen-1") as trace:
        await model.ainvoke("Selam", config=trace.config())

    (generation,) = [
        s for s in capture.spans() if attr(s, "langfuse.observation.type") == "generation"
    ]
    usage = json.loads(attr(generation, "langfuse.observation.usage_details"))
    assert usage["input"] == 12
    assert usage["output"] == 3
    assert attr(generation, "session.id") == "gen-1"


# --- helpers ----------------------------------------------------------------------------------


def test_eval_run_tag() -> None:
    assert eval_run_tag(dt.date(2026, 12, 12)) == "eval-run-2026-12-12"


def test_tool_output_caps_rows() -> None:
    rows = [[i] for i in range(MAX_TRACED_ROWS + 10)]
    out = tool_output({"rows": rows, "row_count": len(rows)})
    assert len(out["rows"]) == MAX_TRACED_ROWS
    assert out["row_count"] == MAX_TRACED_ROWS + 10
    small = {"rows": [[1]]}
    assert tool_output(small) is small
