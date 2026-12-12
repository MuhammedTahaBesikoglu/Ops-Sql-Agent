"""Phase 5 acceptance, against the real stack (Postgres checkpointer + MCP server + DB):

- nothing is written without approval,
- a rejection writes nothing,
- a pending approval survives a process restart (paused in a child process, resumed here).
"""

import json
import subprocess
import sys
import uuid

import pytest

from ops_sql_agent.agent.checkpoint import postgres_checkpointer
from ops_sql_agent.agent.mcp_client import MCPDatabase
from ops_sql_agent.agent.runtime import Agent, resolve_reference_date
from ops_sql_agent.config import PROJECT_ROOT, get_settings
from ops_sql_agent.mcp_server.server import build_server
from tests.hitl_child import QUESTION, TARGET_COUNT, scripted_llm

pytestmark = pytest.mark.integration

APPROVER = "pytest-hitl"
LIMIT = TARGET_COUNT


def _escalations(connect) -> list[tuple]:
    conn = connect("admin")
    return conn.execute(
        "SELECT order_id, reason, priority, approved_by, created_by FROM ops.escalations "
        "WHERE approved_by = %s ORDER BY id",
        (APPROVER,),
    ).fetchall()


@pytest.fixture
def clean(connect):
    """Remove this test's escalations and checkpoints before and after."""
    threads: list[str] = []

    def _wipe() -> None:
        conn = connect("admin")
        conn.execute("DELETE FROM ops.escalations WHERE approved_by = %s", (APPROVER,))
        conn.commit()

    _wipe()
    yield threads
    _wipe()
    with postgres_checkpointer(get_settings()) as saver:
        for thread_id in threads:
            saver.delete_thread(thread_id)


def _pause_in_child_process(thread_id: str) -> dict:
    """Run the agent until the approval request in a separate Python process, which exits."""
    proc = subprocess.run(  # noqa: S603 - fixed argv, our own module
        [sys.executable, "-m", "tests.hitl_child", thread_id],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


async def _resume_in_this_process(thread_id: str, decision: dict):
    settings = get_settings()
    with postgres_checkpointer(settings) as checkpointer:
        async with MCPDatabase.connect(build_server(settings)) as db:
            ref = await resolve_reference_date(db, settings)
            agent = Agent(scripted_llm(), db, ref, settings, checkpointer=checkpointer)
            assert await agent.pending(thread_id) is not None  # survived the restart
            return await agent.resume(thread_id, decision)


async def test_pending_approval_survives_restart_and_approval_writes(connect, clean) -> None:
    thread_id = f"pytest-{uuid.uuid4()}"
    clean.append(thread_id)

    request = _pause_in_child_process(thread_id)
    assert request["type"] == "approval_request"
    plan = request["action"]
    assert plan["count"] == LIMIT
    assert _escalations(connect) == []  # paused: nothing written yet

    run = await _resume_in_this_process(thread_id, {"approved": True, "approved_by": APPROVER})

    rows = _escalations(connect)
    assert [r[0] for r in rows] == plan["order_ids"]
    assert {r[1:] for r in rows} == {("7 günden fazla gecikme", "high", APPROVER, "ops-sql-agent")}
    assert run.state["write_result"]["created_ids"]
    assert f"{LIMIT} eskalasyon kaydı oluşturuldu" in run.answer


async def test_rejection_after_restart_writes_nothing(connect, clean) -> None:
    thread_id = f"pytest-{uuid.uuid4()}"
    clean.append(thread_id)
    _pause_in_child_process(thread_id)

    decision = {"approved": False, "approved_by": APPROVER, "note": "test"}
    run = await _resume_in_this_process(thread_id, decision)

    assert _escalations(connect) == []
    assert "hiçbir kayıt yazılmadı" in run.answer


async def test_asking_again_skips_orders_escalated_earlier(connect, clean) -> None:
    first, second = f"pytest-{uuid.uuid4()}", f"pytest-{uuid.uuid4()}"
    clean.extend([first, second])
    _pause_in_child_process(first)
    await _resume_in_this_process(first, {"approved": True, "approved_by": APPROVER})

    settings = get_settings()
    with postgres_checkpointer(settings) as checkpointer:
        async with MCPDatabase.connect(build_server(settings)) as db:
            ref = await resolve_reference_date(db, settings)
            agent = Agent(scripted_llm(), db, ref, settings, checkpointer=checkpointer)
            run = await agent.ask(QUESTION, thread_id=second)

    assert not run.awaiting_approval
    assert "zaten eskalasyon kaydı var" in run.answer
    assert len(_escalations(connect)) == LIMIT
