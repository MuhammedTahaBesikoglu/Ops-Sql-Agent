"""The few-shot bank (semantic/examples.yaml): valid, runnable, and not leaking the eval set."""

import re

import pytest
import sqlglot
from sqlglot import exp

from evals.run import load_dataset
from ops_sql_agent.config import get_settings
from ops_sql_agent.knowledge import load_examples
from ops_sql_agent.mcp_server.sql_validator import validate_select

EXAMPLES = load_examples(get_settings().few_shot_examples_path)
EVAL_ITEMS = load_dataset()
GOLD_SQL = [item["gold_sql"] for item in EVAL_ITEMS if item["gold_sql"]]
IDS = [f"ex{i:02d}" for i in range(len(EXAMPLES))]


def _normalise_text(text: str) -> str:
    return re.sub(r"\W+", " ", text.casefold()).strip()


def _shape(sql: str) -> str:
    """The SQL with every literal replaced: equal shapes differ only in constants."""
    tree = sqlglot.parse_one(sql, read="postgres")
    tree = tree.transform(lambda node: exp.Placeholder() if isinstance(node, exp.Literal) else node)
    return tree.sql(dialect="postgres", normalize=True, pretty=False)


def test_bank_is_big_enough_with_unique_questions() -> None:
    assert len(EXAMPLES) >= 30
    assert len({e.question for e in EXAMPLES}) == len(EXAMPLES)


@pytest.mark.parametrize("example", EXAMPLES, ids=IDS)
def test_sql_passes_the_agent_validator(example) -> None:
    validated = validate_select(example.sql, 200)
    assert validated.tables, "an example must read at least one table"


def test_no_eval_question_is_copied() -> None:
    eval_questions = {_normalise_text(item["question"]) for item in EVAL_ITEMS}
    copied = [e.question for e in EXAMPLES if _normalise_text(e.question) in eval_questions]
    assert not copied


def test_no_example_is_a_gold_sql_with_other_constants() -> None:
    """Changing only a year, state or payment type of an eval question is not a new example."""
    gold_shapes = {_shape(sql): sql for sql in GOLD_SQL}
    clashes = [e.question for e in EXAMPLES if _shape(e.sql) in gold_shapes]
    assert not clashes


def test_shape_detects_constant_only_changes() -> None:
    a = "SELECT count(*) FROM olist.orders WHERE order_status = 'canceled'"
    b = "SELECT COUNT(*) FROM olist.orders WHERE order_status = 'shipped'"
    assert _shape(a) == _shape(b)
    assert _shape(a) != _shape(b.replace("order_status", "order_id"))


@pytest.mark.integration
@pytest.mark.parametrize("example", EXAMPLES, ids=IDS)
def test_sql_runs_as_agent_reader(example, connect) -> None:
    """Runs without error (on the CI fixture some results may be empty, which is fine)."""
    connect("reader").execute(validate_select(example.sql, 200).sql).fetchall()
