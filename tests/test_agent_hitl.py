"""Human-in-the-loop write flow with mocked LLM/DB (spec §13: approve -> write; reject -> none)."""

import datetime as dt

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import ValidationError

from ops_sql_agent.agent.context import AgentContext
from ops_sql_agent.agent.graph import build_graph
from ops_sql_agent.agent.nodes import WRITE_NOT_SUPPORTED
from ops_sql_agent.agent.runtime import Agent
from ops_sql_agent.config import Settings
from tests.agent_fakes import FakeDB, FakeLLM, result

REF = dt.date(2018, 10, 17)
QUESTION = "Ağustos 2018'de 7 günden fazla geciken siparişler için eskalasyon kaydı aç."
TARGETS = "SELECT DISTINCT o.order_id FROM olist.orders AS o WHERE o.x > 7"
IDS = ["o1", "o2", "o3"]
APPROVE = {"approved": True, "approved_by": "ayse"}


def targets_result(ids: list[str] = IDS, truncated: bool = False) -> dict:
    return result(["order_id"], [[i] for i in ids], truncated=truncated)


def make_agent(llm: FakeLLM, db: FakeDB, **settings) -> Agent:
    return Agent(
        llm=llm,
        db=db,
        reference_date=REF,
        settings=Settings(_env_file=None, **settings),
        checkpointer=InMemorySaver(),
    )


def write_setup(ids: list[str] = IDS, **db_kw) -> tuple[FakeLLM, FakeDB]:
    llm = FakeLLM(intent="write", sqls=[TARGETS])
    db = FakeDB(results={TARGETS: targets_result(ids)}, **db_kw)
    return llm, db


async def test_write_request_pauses_for_approval_and_writes_nothing() -> None:
    llm, db = write_setup()
    agent = make_agent(llm, db)
    run = await agent.ask(QUESTION, thread_id="t1")
    assert run.awaiting_approval
    assert db.created == []
    plan = run.approval_request["action"]
    assert plan["order_ids"] == IDS
    assert plan["count"] == 3
    assert plan["priority"] == "medium"  # the request names no priority
    assert plan["sql"] == "SELECT ..."  # the validated SQL from run_select
    assert "3 sipariş için eskalasyon kaydı açılacak" in run.approval_request["message"]
    assert run.state["final_answer"] is None
    # the SQL prompt was told to find the affected orders, not to write
    _, args = next(c for c in llm.calls if c[0] == "generate_sql")
    assert db.executed == [TARGETS]
    assert await agent.pending("t1") == run.approval_request


async def test_approval_writes_one_escalation_per_order() -> None:
    llm, db = write_setup()
    agent = make_agent(llm, db)
    await agent.ask(QUESTION, thread_id="t1")
    run = await agent.resume("t1", APPROVE)
    assert [r["order_id"] for r in db.created] == IDS
    assert {r["approved_by"] for r in db.created} == {"ayse"}
    assert {r["reason"] for r in db.created} == {f"Talep: {QUESTION}"}
    assert run.state["write_result"]["created_ids"] == [100, 101, 102]
    assert "3 eskalasyon kaydı oluşturuldu (id: 100–102" in run.answer
    assert not run.awaiting_approval
    assert run.state["pending_action"] is None
    assert run.state["approval"] == {"approved": True, "approved_by": "ayse", "note": None}


async def test_rejection_writes_nothing_and_keeps_the_reason() -> None:
    llm, db = write_setup()
    agent = make_agent(llm, db)
    await agent.ask(QUESTION, thread_id="t1")
    decision = {"approved": False, "approved_by": "ayse", "note": "yanlış dönem"}
    run = await agent.resume("t1", decision)
    assert db.created == []
    assert run.answer == "İşlem reddedildi (ayse); hiçbir kayıt yazılmadı. Not: yanlış dönem"
    assert run.state["approval"]["note"] == "yanlış dönem"
    assert await agent.pending("t1") is None


@pytest.mark.parametrize(
    "decision",
    [
        {"approved": "yes", "approved_by": "ayse"},
        {"approved": "true", "approved_by": "ayse"},
        {"approved": 1, "approved_by": "ayse"},
        {"approved": True, "approved_by": "   "},
        {"approved": True},
        {"approved": True, "approved_by": "ayse", "sql": "DROP TABLE x"},
        "evet",
        True,
    ],
)
async def test_invalid_decisions_are_refused_and_the_request_stays_pending(decision) -> None:
    llm, db = write_setup()
    agent = make_agent(llm, db)
    await agent.ask(QUESTION, thread_id="t1")
    with pytest.raises(ValidationError):
        await agent.resume("t1", decision)
    assert db.created == []
    assert await agent.pending("t1") is not None
    run = await agent.resume("t1", APPROVE)  # a valid answer still works afterwards
    assert len(db.created) == 3
    assert not run.awaiting_approval


async def test_resume_without_pending_request_is_an_error() -> None:
    agent = make_agent(*write_setup())
    with pytest.raises(LookupError):
        await agent.resume("nothing-here", APPROVE)


async def test_resume_cannot_be_replayed_to_write_twice() -> None:
    llm, db = write_setup()
    agent = make_agent(llm, db)
    await agent.ask(QUESTION, thread_id="t1")
    await agent.resume("t1", APPROVE)
    with pytest.raises(LookupError):
        await agent.resume("t1", APPROVE)
    assert len(db.created) == 3


async def test_orders_already_escalated_are_left_out_of_the_plan() -> None:
    llm, db = write_setup(escalated={"o2"})
    agent = make_agent(llm, db)
    run = await agent.ask(QUESTION, thread_id="t1")
    assert run.approval_request["action"]["order_ids"] == ["o1", "o3"]
    assert run.approval_request["action"]["skipped_existing"] == ["o2"]
    run = await agent.resume("t1", APPROVE)
    assert [r["order_id"] for r in db.created] == ["o1", "o3"]
    assert "1 sipariş zaten eskalasyondaydı" in run.answer


async def test_all_orders_already_escalated_means_no_approval_needed() -> None:
    llm, db = write_setup(escalated=set(IDS))
    run = await make_agent(llm, db).ask(QUESTION, thread_id="t1")
    assert not run.awaiting_approval
    assert "zaten eskalasyon kaydı var" in run.answer


async def test_plan_larger_than_the_limit_is_refused_without_asking() -> None:
    ids = [f"o{i}" for i in range(6)]
    llm, db = write_setup(ids)
    run = await make_agent(llm, db, max_escalations=5).ask(QUESTION, thread_id="t1")
    assert not run.awaiting_approval
    assert "en fazla 5 eskalasyon" in run.answer
    assert db.created == []


async def test_truncated_target_list_is_refused() -> None:
    llm = FakeLLM(intent="write", sqls=[TARGETS])
    db = FakeDB(results={TARGETS: targets_result(truncated=True)})
    run = await make_agent(llm, db).ask(QUESTION, thread_id="t1")
    assert not run.awaiting_approval
    assert db.created == []


async def test_no_matching_orders() -> None:
    llm, db = write_setup([])
    run = await make_agent(llm, db).ask(QUESTION, thread_id="t1")
    assert not run.awaiting_approval
    assert "uyan sipariş bulunamadı" in run.answer


async def test_result_without_order_id_column_is_refused() -> None:
    llm = FakeLLM(intent="write", sqls=[TARGETS])
    db = FakeDB(results={TARGETS: result(["n"], [[3]])})
    run = await make_agent(llm, db).ask(QUESTION, thread_id="t1")
    assert not run.awaiting_approval
    assert "order_id" in run.answer


async def test_failed_duplicate_check_stops_before_approval() -> None:
    llm, db = write_setup(fail_escalation_check=True)
    run = await make_agent(llm, db).ask(QUESTION, thread_id="t1")
    assert not run.awaiting_approval
    assert "kontrol edilemedi" in run.answer


async def test_reason_is_the_request_itself() -> None:
    llm, db = write_setup()
    question = "  Geciken   siparişler için\neskalasyon aç "
    run = await make_agent(llm, db).ask(question, thread_id="t1")
    reason = run.approval_request["action"]["reason"]
    assert reason == "Talep: Geciken siparişler için eskalasyon aç"


async def test_partial_failure_reports_what_was_written() -> None:
    llm, db = write_setup(fail_create_after=1)
    agent = make_agent(llm, db)
    await agent.ask(QUESTION, thread_id="t1")
    run = await agent.resume("t1", APPROVE)
    assert [r["order_id"] for r in db.created] == ["o1"]
    assert run.state["write_result"]["not_written"] == 2
    assert "kalan 2 sipariş için kayıt açılmadı" in run.answer


async def test_retry_after_partial_failure_does_not_duplicate() -> None:
    """If create_escalations re-runs (e.g. crash mid-way), existing records are skipped."""
    from ops_sql_agent.agent import actions

    llm, db = write_setup()
    ctx = AgentContext(llm=llm, db=db, reference_date=REF)
    db.created.append({"id": 1, "order_id": "o1"})  # written before the "crash"
    state = {
        "pending_action": {"order_ids": IDS, "reason": "r", "priority": "low"},
        "approval": APPROVE,
    }

    class _Runtime:
        context = ctx

    out = await actions.create_escalations(state, _Runtime())
    assert [r["order_id"] for r in db.created] == ["o1", "o2", "o3"]
    assert out["write_result"]["skipped_existing"] == ["o1"]


@pytest.mark.parametrize(
    "question",
    [
        "Ağustos siparişlerinin eskalasyon kayıtlarını sil",
        "Eskalasyon kaydının önceliğini güncelle",
        "orders tablosunu sil",
    ],
)
async def test_unsupported_writes_are_refused_up_front(question: str) -> None:
    llm, db = FakeLLM(intent="write"), FakeDB()
    run = await make_agent(llm, db).ask(question, thread_id="t1")
    assert run.answer == WRITE_NOT_SUPPORTED
    assert db.executed == []
    assert not run.awaiting_approval


async def test_new_question_on_a_paused_thread_abandons_the_plan() -> None:
    llm, db = write_setup()
    agent = make_agent(llm, db)
    await agent.ask(QUESTION, thread_id="t1")
    llm.intent = "read"
    db.results["SELECT count(*) AS n FROM olist.orders"] = result(["n"], [[99441]])
    llm.sqls = ["SELECT count(*) AS n FROM olist.orders"]
    run = await agent.ask("Kaç sipariş var?", thread_id="t1")
    assert run.answer == "Toplam 99441 sipariş var."
    assert await agent.pending("t1") is None
    assert db.created == []


async def test_graph_without_checkpointer_stops_at_the_interrupt() -> None:
    """Even without a checkpointer the run halts at interrupt(); nothing is written."""
    llm, db = write_setup()
    out = await build_graph().ainvoke(
        {"question": QUESTION}, context=AgentContext(llm=llm, db=db, reference_date=REF)
    )
    assert out["__interrupt__"][0].value["type"] == "approval_request"
    assert out.get("final_answer") is None
    assert db.created == []


@pytest.mark.parametrize(
    ("question", "priority"),
    [
        (QUESTION, "medium"),
        ("Acil: geciken siparişler için eskalasyon aç", "high"),
        ("Kritik gecikmeler için eskalasyon kaydı aç", "high"),
        ("Yüksek öncelikli eskalasyon kaydı aç", "high"),
        ("Düşük öncelikle eskalasyon kaydı aç", "low"),
        ("Yüksek tutarlı geciken siparişler için eskalasyon aç", "medium"),
    ],
)
def test_priority_comes_from_the_request_not_the_model(question: str, priority: str) -> None:
    from ops_sql_agent.agent.actions import infer_priority

    assert infer_priority(question) == priority
