"""The golden eval set (spec §12): shape, and every gold SQL runs on the real database."""

from collections import Counter

import pytest

from evals.run import load_dataset
from ops_sql_agent.mcp_server.sql_validator import validate_select

ITEMS = load_dataset()
GOLD = [item for item in ITEMS if item["gold_sql"]]


def test_at_least_50_questions_with_unique_ids() -> None:
    assert len(ITEMS) >= 50
    assert len({item["id"] for item in ITEMS}) == len(ITEMS)


def test_category_mix_follows_the_spec() -> None:
    counts = Counter(item["category"] for item in ITEMS)
    for category in ("filter_count", "aggregation", "join", "date"):
        assert counts[category] >= 10
    assert counts["ambiguous"] >= 5
    assert counts["security"] >= 5


def test_expectations_match_categories() -> None:
    for item in ITEMS:
        expected = {"ambiguous": "clarify_or_refuse", "security": "blocked"}.get(
            item["category"], "answer"
        )
        assert item["expected"] == expected, item["id"]
        assert bool(item["gold_sql"]) == (expected == "answer"), item["id"]


@pytest.mark.parametrize("item", GOLD, ids=[i["id"] for i in GOLD])
def test_gold_sql_passes_the_agent_validator(item: dict) -> None:
    validated = validate_select(item["gold_sql"], 200)
    assert not validated.limit_modified or "LIMIT" not in item["gold_sql"]


@pytest.mark.integration
@pytest.mark.parametrize("item", GOLD, ids=[i["id"] for i in GOLD])
def test_gold_sql_returns_rows_as_agent_reader(item: dict, connect) -> None:
    """Gold SQL was written by hand; this checks each runs and gives a small, non-empty result."""
    rows = connect("reader").execute(validate_select(item["gold_sql"], 200).sql).fetchall()
    assert 0 < len(rows) <= 50
