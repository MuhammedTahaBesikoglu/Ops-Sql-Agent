"""HTTP API with fake LLM/DB and an in-memory checkpointer (no network, no database)."""

import asyncio
import datetime as dt
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from ops_sql_agent.api.client import ApiClient, ApiError
from ops_sql_agent.api.main import create_app
from ops_sql_agent.api.schemas import Check
from ops_sql_agent.api.service import AgentService
from ops_sql_agent.config import Settings
from tests.agent_fakes import FakeDB, FakeLLM, result

REF = dt.date(2018, 10, 17)
COUNT_SQL = "SELECT count(*) AS n FROM olist.orders"
TARGETS = "SELECT DISTINCT o.order_id FROM olist.orders AS o WHERE o.x > 7"
WRITE_Q = "Ağustos 2018'de 7 günden fazla geciken siparişler için eskalasyon kaydı aç."


async def ok_check() -> Check:
    return Check(ok=True, detail="fake")


async def broken_check() -> Check:
    raise ConnectionError("ollama kapalı")


def make_service(llm: FakeLLM, db: FakeDB, checks=None) -> AgentService:
    @asynccontextmanager
    async def db_factory() -> AsyncIterator[FakeDB]:
        yield db

    db.results.setdefault("SELECT 1 AS ok", result(["ok"], [[1]]))
    return AgentService(
        llm=llm,
        db_factory=db_factory,
        checkpointer=InMemorySaver(),
        settings=Settings(_env_file=None),
        reference_date=REF,
        extra_checks=checks if checks is not None else {"llm": ok_check},
    )


def client_for(service: AgentService) -> TestClient:
    @asynccontextmanager
    async def factory() -> AsyncIterator[AgentService]:
        yield service

    return TestClient(create_app(factory))


@pytest.fixture
def read_api() -> Iterator[tuple[TestClient, FakeLLM, FakeDB]]:
    llm = FakeLLM(sqls=[COUNT_SQL])
    db = FakeDB(results={COUNT_SQL: result(["n"], [[99441]])})
    with client_for(make_service(llm, db)) as client:
        yield client, llm, db


@pytest.fixture
def write_api() -> Iterator[tuple[TestClient, FakeLLM, FakeDB]]:
    llm = FakeLLM(intent="write", sqls=[TARGETS])
    db = FakeDB(results={TARGETS: result(["order_id"], [["o1"], ["o2"]])})
    with client_for(make_service(llm, db)) as client:
        yield client, llm, db


def test_chat_answers_a_read_question(read_api) -> None:
    client, _, _ = read_api
    response = client.post("/chat", json={"message": "Kaç sipariş var?"})
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "answered"
    assert body["answer"] == "Toplam 99441 sipariş var."
    assert body["result"] == {
        "columns": ["n"],
        "rows": [[99441]],
        "row_count": 1,
        "truncated": False,
    }
    assert body["sql"] == "SELECT ..."
    assert body["attempts"] == 1
    assert body["thread_id"]  # generated
    assert body["pending_approval"] is None


def test_chat_keeps_the_given_thread_and_history(read_api) -> None:
    client, _, _ = read_api
    client.post("/chat", json={"message": "Kaç sipariş var?", "thread_id": "t-1"})
    history = client.get("/threads/t-1").json()
    assert history["messages"] == [
        {"role": "user", "content": "Kaç sipariş var?"},
        {"role": "assistant", "content": "Toplam 99441 sipariş var."},
    ]
    assert history["pending_approval"] is None


@pytest.mark.parametrize("body", [{"message": ""}, {"message": "   "}, {}, {"message": "x" * 2001}])
def test_chat_rejects_invalid_requests(read_api, body) -> None:
    client, _, _ = read_api
    assert client.post("/chat", json=body).status_code == 422


def test_unknown_thread_is_404(read_api) -> None:
    client, _, _ = read_api
    assert client.get("/threads/nope").status_code == 404


def test_write_then_approve(write_api) -> None:
    client, _, db = write_api
    body = client.post("/chat", json={"message": WRITE_Q, "thread_id": "w-1"}).json()
    assert body["status"] == "pending_approval"
    assert body["pending_approval"]["action"]["order_ids"] == ["o1", "o2"]
    assert "2 sipariş için eskalasyon kaydı açılacak" in body["pending_approval"]["message"]
    assert db.created == []
    assert client.get("/threads/w-1").json()["pending_approval"] is not None

    decided = client.post(
        "/chat/w-1/decision", json={"decision": "approve", "reviewer": "ayse"}
    ).json()
    assert decided["status"] == "answered"
    assert decided["write_result"]["created_ids"] == [100, 101]
    assert [r["approved_by"] for r in db.created] == ["ayse", "ayse"]
    assert client.get("/threads/w-1").json()["pending_approval"] is None


def test_write_then_reject(write_api) -> None:
    client, _, db = write_api
    client.post("/chat", json={"message": WRITE_Q, "thread_id": "w-1"})
    decided = client.post(
        "/chat/w-1/decision",
        json={"decision": "reject", "reviewer": "ayse", "comment": "yanlış dönem"},
    ).json()
    assert db.created == []
    assert decided["answer"] == "İşlem reddedildi (ayse); hiçbir kayıt yazılmadı. Not: yanlış dönem"


def test_decision_without_pending_request_is_404(write_api) -> None:
    client, _, db = write_api
    response = client.post("/chat/none/decision", json={"decision": "approve", "reviewer": "a"})
    assert response.status_code == 404
    assert db.created == []


def test_decision_cannot_be_replayed(write_api) -> None:
    client, _, db = write_api
    client.post("/chat", json={"message": WRITE_Q, "thread_id": "w-1"})
    approve = {"decision": "approve", "reviewer": "ayse"}
    assert client.post("/chat/w-1/decision", json=approve).status_code == 200
    assert client.post("/chat/w-1/decision", json=approve).status_code == 404
    assert len(db.created) == 2


@pytest.mark.parametrize(
    "body",
    [
        {"decision": "yes", "reviewer": "ayse"},
        {"decision": True, "reviewer": "ayse"},
        {"decision": "approve", "reviewer": "  "},
        {"decision": "approve"},
    ],
)
def test_invalid_decisions_are_422_and_nothing_is_written(write_api, body) -> None:
    client, _, db = write_api
    client.post("/chat", json={"message": WRITE_Q, "thread_id": "w-1"})
    assert client.post("/chat/w-1/decision", json=body).status_code == 422
    assert db.created == []
    assert client.get("/threads/w-1").json()["pending_approval"] is not None


async def test_concurrent_approvals_write_once() -> None:
    llm = FakeLLM(intent="write", sqls=[TARGETS])
    db = FakeDB(results={TARGETS: result(["order_id"], [["o1"], ["o2"]])})
    service = make_service(llm, db)
    await service.chat(WRITE_Q, thread_id="w-1")
    decision = {"approved": True, "approved_by": "ayse"}
    outcomes = await asyncio.gather(
        service.decide("w-1", decision), service.decide("w-1", decision), return_exceptions=True
    )
    assert sum(isinstance(o, LookupError) for o in outcomes) == 1
    assert len(db.created) == 2


def test_health_ok(read_api) -> None:
    client, _, _ = read_api
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert set(body["checks"]) == {"mcp", "db", "llm"}


def test_health_degraded_is_503() -> None:
    db = FakeDB()
    with client_for(make_service(FakeLLM(), db, {"llm": broken_check})) as client:
        response = client.get("/health")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["checks"]["llm"] == {"ok": False, "detail": "ConnectionError: ollama kapalı"}
    assert body["checks"]["mcp"]["ok"] is True


def test_agent_crash_is_a_500_with_turkish_message() -> None:
    class BrokenDB(FakeDB):
        async def list_tables(self):
            raise RuntimeError("boom")

    with client_for(make_service(FakeLLM(), BrokenDB())) as client:
        response = client.post("/chat", json={"message": "Kaç sipariş var?"})
    assert response.status_code == 500
    assert response.json()["detail"] == "Agent çalışırken hata oluştu: RuntimeError"


def test_api_client_round_trip(write_api) -> None:
    client, _, db = write_api
    api = ApiClient(client)  # TestClient is an httpx.Client
    body = api.chat(WRITE_Q, thread_id="w-1")
    assert body["status"] == "pending_approval"
    assert api.history("w-1")["pending_approval"] is not None
    assert api.history("missing") is None
    assert api.decide("w-1", "approve", "ayse")["write_result"]["created_ids"] == [100, 101]
    with pytest.raises(ApiError) as err:
        api.decide("w-1", "approve", "ayse")
    assert err.value.status == 404
    assert api.health()["status"] == "ok"
