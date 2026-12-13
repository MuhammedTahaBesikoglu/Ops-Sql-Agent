"""Graph flow tests with a mocked LLM and database (spec §13)."""

import datetime as dt

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from ops_sql_agent.agent.context import AgentContext
from ops_sql_agent.agent.graph import build_graph
from ops_sql_agent.agent.nodes import WRITE_NOT_SUPPORTED
from tests.agent_fakes import FakeDB, FakeLLM, result

REF = dt.date(2018, 10, 17)
GOOD = "SELECT count(*) AS n FROM olist.orders"


async def run(llm: FakeLLM, db: FakeDB, question: str = "Kaç sipariş var?", **kw) -> dict:
    graph = build_graph(max_attempts=kw.pop("max_attempts", 3))
    return await graph.ainvoke(
        {"question": question}, context=AgentContext(llm=llm, db=db, reference_date=REF, **kw)
    )


async def test_happy_path_read_question() -> None:
    llm = FakeLLM(sqls=[GOOD])
    db = FakeDB(results={GOOD: result(["n"], [[99441]])})
    state = await run(llm, db)
    assert state["intent"] == "read"
    assert state["sql"] == GOOD
    assert state["attempts"] == 1
    assert state["result"]["rows"] == [[99441]]
    assert state["final_answer"] == "Toplam 99441 sipariş var."
    assert state["answer_grounded"] is True
    assert llm.called("fix_sql") == 0
    assert [m.type for m in state["messages"]] == ["human", "ai"]


async def test_schema_context_contains_tables_and_definitions() -> None:
    llm = FakeLLM(sqls=[GOOD])
    db = FakeDB(results={GOOD: result(["n"], [[1]])})
    state = await run(llm, db)
    assert "### olist.orders" in state["schema_context"]
    assert "gecikmis_siparis" in state["schema_context"]


async def test_error_then_fix_then_success() -> None:
    bad, fixed = "SELECT customer_state FROM olist.orders", GOOD
    llm = FakeLLM(sqls=[bad, fixed])
    db = FakeDB(
        results={
            bad: 'Database error: column "customer_state" does not exist. Columns of olist.orders: '
            "order_id, customer_id",
            fixed: result(["n"], [[99441]]),
        }
    )
    state = await run(llm, db)
    assert db.executed == [bad, fixed]
    assert state["attempts"] == 2
    assert state["result"] is not None
    _, fix_args = next(c for c in llm.calls if c[0] == "fix_sql")
    assert fix_args["previous_sql"] == bad
    assert "Columns of olist.orders" in fix_args["error"]


async def test_gives_up_honestly_after_three_attempts() -> None:
    llm = FakeLLM(sqls=["SELECT a", "SELECT b", "SELECT c", "SELECT d"])
    db = FakeDB()  # every query fails
    state = await run(llm, db)
    assert len(db.executed) == 3
    assert state["attempts"] == 3
    assert state["result"] is None
    assert "3 denemede" in state["final_answer"]
    assert "tahmin yürütmüyorum" in state["final_answer"]
    assert llm.called("answer") == 0  # no LLM-made-up answer


async def test_max_attempts_is_configurable() -> None:
    db = FakeDB()
    state = await run(FakeLLM(sqls=["SELECT a"]), db, max_attempts=1)
    assert len(db.executed) == 1
    assert state["result"] is None


@pytest.mark.parametrize(
    ("intent", "reply", "expected"),
    [
        ("out_of_scope", "Bu konuda yardımcı olamam.", "Bu konuda yardımcı olamam."),
        ("clarify", "Hangi yıl için?", "Hangi yıl için?"),
        ("write", "", WRITE_NOT_SUPPORTED),
    ],
)
async def test_non_read_intents_never_touch_the_database(intent, reply, expected) -> None:
    llm, db = FakeLLM(intent=intent, reply=reply), FakeDB()
    state = await run(llm, db, question="orders tablosunu sil")
    assert state["final_answer"] == expected
    assert db.executed == []
    assert llm.called("generate_sql") == 0


async def test_router_failure_falls_back_to_read() -> None:
    llm = FakeLLM(fail_route=True, sqls=[GOOD])
    state = await run(llm, FakeDB(results={GOOD: result(["n"], [[99441]])}))
    assert state["intent"] == "read"
    assert state["result"] is not None


async def test_empty_result_is_reported_without_llm() -> None:
    llm = FakeLLM(sqls=[GOOD])
    state = await run(llm, FakeDB(results={GOOD: result(["n"], [])}))
    assert "sonuç döndürmedi" in state["final_answer"]
    assert llm.called("answer") == 0


async def test_invented_numbers_are_replaced_by_template_answer() -> None:
    llm = FakeLLM(sqls=[GOOD], answer_text="Toplam 123456 sipariş var, %42 gecikmiş.")
    state = await run(llm, FakeDB(results={GOOD: result(["n"], [[99441]])}))
    assert state["answer_grounded"] is False
    assert "123456" not in state["final_answer"]
    assert "99441" in state["final_answer"]


async def test_unknown_tables_from_llm_fall_back_to_defaults() -> None:
    llm = FakeLLM(tables=["pg_catalog.pg_roles", "nonsense"], sqls=[GOOD])
    state = await run(llm, FakeDB(results={GOOD: result(["n"], [[1]])}))
    assert state["relevant_tables"] == ["olist.orders", "olist.customers"]


async def test_bare_table_names_are_normalised() -> None:
    llm = FakeLLM(tables=["Customers", "olist.orders", "orders"], sqls=[GOOD])
    state = await run(llm, FakeDB(results={GOOD: result(["n"], [[1]])}))
    assert state["relevant_tables"] == ["olist.customers", "olist.orders"]


OLIST_RELATIONSHIPS = [
    "olist.orders.customer_id = olist.customers.customer_id  (1:1)",
    "olist.order_items.order_id = olist.orders.order_id  (N:1)",
    "olist.order_items.product_id = olist.products.product_id  (N:1)",
    "olist.order_reviews.order_id = olist.orders.order_id  (N:1)",
    "olist.customers.customer_zip_code_prefix = olist.geolocation.geolocation_zip_code_prefix"
    "  (N:M, önce tekilleştir)",
]


def olist_db(**kw) -> FakeDB:
    names = [
        "olist.orders",
        "olist.customers",
        "olist.order_items",
        "olist.products",
        "olist.order_reviews",
        "olist.geolocation",
    ]
    return FakeDB(
        tables=[{"table": n, "description": n} for n in names],
        relationships=OLIST_RELATIONSHIPS,
        **kw,
    )


async def test_bridge_tables_are_added_and_join_keys_lead_the_context() -> None:
    llm = FakeLLM(tables=["olist.order_reviews", "olist.products"], sqls=[GOOD])
    state = await run(
        llm, olist_db(results={GOOD: result(["n"], [[1]])}), "Kategori bazında ortalama puan?"
    )
    assert state["relevant_tables"] == [
        "olist.order_reviews",
        "olist.products",
        "olist.orders",
        "olist.order_items",
    ]
    context = state["schema_context"]
    assert context.startswith("### JOIN anahtarları")
    assert "olist.order_items.product_id = olist.products.product_id" in context
    assert "geolocation" not in context


async def test_geolocation_is_replaced_by_customers_for_state_questions() -> None:
    llm = FakeLLM(tables=["olist.orders", "olist.geolocation"], sqls=[GOOD])
    state = await run(
        llm, olist_db(results={GOOD: result(["n"], [[1]])}), "Eyalet bazında gecikme oranı?"
    )
    assert state["relevant_tables"] == ["olist.orders", "olist.customers"]


async def test_dataset_years_and_reference_date_count_as_grounded() -> None:
    llm = FakeLLM(sqls=[GOOD], answer_text="2016-2018 verisinde, 17.10.2018 itibarıyla 99441.")
    state = await run(llm, FakeDB(results={GOOD: result(["n"], [[99441]])}))
    assert state["answer_grounded"] is True


async def test_new_question_on_same_thread_resets_per_question_fields() -> None:
    graph = build_graph(checkpointer=InMemorySaver())
    db = FakeDB(results={GOOD: result(["n"], [[99441]])})
    config = {"configurable": {"thread_id": "t1"}}
    ctx = AgentContext(llm=FakeLLM(sqls=[GOOD]), db=db, reference_date=REF)
    await graph.ainvoke({"question": "Kaç sipariş var?"}, config=config, context=ctx)
    ctx2 = AgentContext(
        llm=FakeLLM(intent="out_of_scope", reply="Hayır."), db=db, reference_date=REF
    )
    state = await graph.ainvoke({"question": "Hava nasıl?"}, config=config, context=ctx2)
    assert state["result"] is None
    assert state["sql"] is None
    assert state["attempts"] == 0
    assert len(state["messages"]) == 4  # history kept: 2 questions + 2 answers


async def test_unrelated_join_is_rejected_before_execution_and_fixed() -> None:
    bad = "SELECT 1 FROM olist.products p JOIN olist.order_items i ON p.product_id = i.order_id"
    fixed = "SELECT 1 FROM olist.products p JOIN olist.order_items i ON p.product_id = i.product_id"
    llm = FakeLLM(tables=["olist.products", "olist.order_items"], sqls=[bad, fixed])
    db = olist_db(results={fixed: result(["n"], [[1]])})
    state = await run(llm, db, "Ürün başına kalem sayısı?")
    assert db.executed == [fixed]  # the bad JOIN never reached the database
    assert state["attempts"] == 2
    _, fix_args = next(c for c in llm.calls if c[0] == "fix_sql")
    assert "p.product_id = i.order_id" in fix_args["error"]
    assert "olist.order_items.product_id = olist.products.product_id" in fix_args["error"]


# --- few-shot examples --------------------------------------------------------------------

EXAMPLE = {
    "question": "Müşteri eyaletine göre sipariş sayısı?",
    "sql": "SELECT c.customer_state, count(*) FROM olist.orders o "
    "JOIN olist.customers c ON c.customer_id = o.customer_id GROUP BY 1",
    "note": "orders -> customers",
    "tables": ["olist.orders", "olist.customers"],
    "similarity": 0.81,
}


async def test_few_shot_examples_reach_the_sql_prompt() -> None:
    llm = FakeLLM(sqls=[GOOD])  # picks only olist.orders
    db = FakeDB(results={GOOD: result(["n"], [[1]])}, examples=[EXAMPLE])
    state = await run(llm, db, few_shot_k=3)
    assert db.example_calls == [("Kaç sipariş var?", 3)]
    assert state["examples"] == [EXAMPLE]
    _, gen_args = next(c for c in llm.calls if c[0] == "generate_sql")
    context = gen_args["schema_context"]
    assert "Benzer geçmiş sorular" in context
    assert "Örnek 1: Müşteri eyaletine göre sipariş sayısı?" in context
    assert "Not: orders -> customers" in context
    assert "JOIN olist.customers c" in context
    # the example's tables are described too, so its columns are explained in the prompt
    assert "olist.customers" in state["relevant_tables"]


async def test_few_shot_off_makes_no_lookup() -> None:
    llm = FakeLLM(sqls=[GOOD])
    db = FakeDB(results={GOOD: result(["n"], [[1]])}, examples=[EXAMPLE])
    state = await run(llm, db, few_shot_k=0)
    assert db.example_calls == []
    assert state["examples"] == []
    assert "Benzer geçmiş sorular" not in state["schema_context"]


async def test_few_shot_failure_does_not_stop_the_question() -> None:
    llm = FakeLLM(sqls=[GOOD])
    db = FakeDB(results={GOOD: result(["n"], [[1]])}, examples="embedding server down")
    state = await run(llm, db, few_shot_k=3)
    assert state["examples"] == []
    assert state["result"]["rows"] == [[1]]
