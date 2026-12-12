"""Streamlit UI driven by AppTest, against the real API app with fake LLM/DB."""

from collections.abc import Iterator

import pytest
from streamlit.testing.v1 import AppTest

from ops_sql_agent.api.client import ApiClient
from tests.agent_fakes import FakeDB, FakeLLM, result
from tests.test_api import COUNT_SQL, TARGETS, WRITE_Q, client_for, make_service

UI = "../ui/app.py"


def button(at: AppTest, label: str):
    return next(b for b in at.button if b.label == label)


def app_with(llm: FakeLLM, db: FakeDB) -> Iterator[AppTest]:
    with client_for(make_service(llm, db)) as client:
        at = AppTest.from_file(UI, default_timeout=30)
        at.session_state["api"] = ApiClient(client)
        yield at.run()


@pytest.fixture
def read_ui() -> Iterator[AppTest]:
    llm = FakeLLM(sqls=[COUNT_SQL])
    yield from app_with(llm, FakeDB(results={COUNT_SQL: result(["n"], [[99441]])}))


@pytest.fixture
def write_ui() -> Iterator[tuple[AppTest, FakeDB]]:
    db = FakeDB(results={TARGETS: result(["order_id"], [["o1"], ["o2"]])})
    for at in app_with(FakeLLM(intent="write", sqls=[TARGETS]), db):
        yield at, db


def test_first_screen(read_ui: AppTest) -> None:
    at = read_ui
    assert not at.exception
    assert at.title[0].value == "📦 Operasyon veri asistanı"
    labels = [b.label for b in at.sidebar.button]
    assert "Toplam kaç sipariş var?" in labels
    assert "Yeni konuşma" in labels
    assert not at.chat_input[0].disabled


def test_question_shows_answer_sql_and_table(read_ui: AppTest) -> None:
    at = read_ui.chat_input[0].set_value("Kaç sipariş var?").run()
    assert not at.exception
    messages = [m.value for m in at.markdown]
    assert "Kaç sipariş var?" in messages
    assert "Toplam 99441 sipariş var." in messages
    assert "SQL ve sonuç" in [e.label for e in at.main.expander]
    assert at.code[0].value == "SELECT ..."
    assert at.dataframe[0].value.iloc[0, 0] == 99441


def test_example_button_asks_the_question(read_ui: AppTest) -> None:
    at = button(read_ui, "Toplam kaç sipariş var?").click().run()
    assert "Toplam 99441 sipariş var." in [m.value for m in at.markdown]


def test_write_request_shows_approval_and_blocks_new_questions(write_ui) -> None:
    at, db = write_ui
    at = at.chat_input[0].set_value(WRITE_Q).run()
    assert not at.exception
    assert any("2 sipariş için eskalasyon kaydı açılacak" in w.value for w in at.warning)
    assert at.chat_input[0].disabled
    assert db.created == []


def test_approve_button_writes(write_ui) -> None:
    at, db = write_ui
    at = at.chat_input[0].set_value(WRITE_Q).run()
    at = button(at, "Onayla").click().run()
    assert not at.exception
    assert [r["approved_by"] for r in db.created] == ["operasyon", "operasyon"]
    assert any("2 eskalasyon kaydı oluşturuldu" in m.value for m in at.markdown)
    assert not at.warning
    assert not at.chat_input[0].disabled


def test_reject_button_writes_nothing(write_ui) -> None:
    at, db = write_ui
    at = at.chat_input[0].set_value(WRITE_Q).run()
    at.text_input(key="decision_comment").set_value("yanlış dönem")
    at = button(at, "Reddet").click().run()
    assert db.created == []
    assert any("hiçbir kayıt yazılmadı. Not: yanlış dönem" in m.value for m in at.markdown)


def test_reviewer_name_is_required(write_ui) -> None:
    at, db = write_ui
    at = at.chat_input[0].set_value(WRITE_Q).run()
    at.text_input(key="reviewer").set_value("  ")
    at = button(at, "Onayla").click().run()
    assert db.created == []
    assert at.error[0].value == "Onaylayan adını kenar çubuğuna yaz."
