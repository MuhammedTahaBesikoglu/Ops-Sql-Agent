"""Eval result matching and aggregates (evals/metrics.py, evals/report.py)."""

import datetime as dt
from decimal import Decimal

import pytest

from evals.metrics import compare_results, normalize, percentile, summarize
from evals.report import render_report


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Decimal("4.0864"), 4.0864),
        (99441, 99441.0),
        ("23871", 23871.0),
        ("12.50", 12.5),
        ("  SP ", "sp"),
        ("4869f7a5dfa277a7dca6462dcf3b52b2", "4869f7a5dfa277a7dca6462dcf3b52b2"),
        ("1e5", "1e5"),  # ids may look like exponents: never parsed as numbers
        (dt.datetime(2018, 8, 1), "2018-08-01"),
        ("2018-08-01T00:00:00", "2018-08-01"),
        (None, None),
    ],
)
def test_normalize(value, expected) -> None:
    assert normalize(value) == expected


def test_same_rows_in_another_order_with_other_column_names() -> None:
    gold = [("SP", 23871), ("RJ", 6571)]
    agent = [["RJ", "6571"], ["SP", "23871"]]
    assert compare_results(gold, agent).correct


def test_extra_agent_columns_are_allowed() -> None:
    gold = [("SP", 10)]
    agent = [["São Paulo", "SP", 10]]
    match = compare_results(gold, agent)
    assert match.correct
    assert match.column_map == (1, 2)


def test_columns_in_another_order() -> None:
    assert compare_results([(5, "a"), (3, "b")], [["b", 3], ["a", 5]]).correct


def test_rounded_average_passes_but_integer_rounding_does_not() -> None:
    gold = [(Decimal("4.0864206240425703"),)]
    assert compare_results(gold, [[4.09]]).correct
    assert compare_results(gold, [[4.1]]).correct
    assert not compare_results([(Decimal("12.0936"),)], [[12]]).correct


def test_counts_must_be_exact() -> None:
    # 96478 orders have status 'delivered'; 96470 of them also have a delivery date
    match = compare_results([(96470,)], [[96478]])
    assert not match.correct
    assert "kolon" in match.reason


def test_ratio_is_not_a_percentage() -> None:
    assert not compare_results([(Decimal("8.11"),)], [[0.0811]]).correct


def test_row_count_must_match() -> None:
    match = compare_results([("SP", 1), ("RJ", 2)], [["SP", 1]])
    assert not match.correct
    assert "satır sayısı" in match.reason


def test_values_present_but_paired_wrongly() -> None:
    gold = [("SP", 1), ("RJ", 2)]
    agent = [["SP", 2], ["RJ", 1]]
    match = compare_results(gold, agent)
    assert not match.correct
    assert "satırlar" in match.reason


def test_duplicate_value_columns_try_every_assignment() -> None:
    gold = [(1, 2), (2, 1)]
    agent = [[2, 1], [1, 2]]  # both agent columns fit both gold columns by values
    assert compare_results(gold, agent).correct


def test_empty_results_match() -> None:
    assert compare_results([], []).correct


def test_percentile() -> None:
    assert percentile([], 50) is None
    assert percentile([3.0, 1.0, 2.0], 50) == 2.0
    assert percentile([float(i) for i in range(1, 21)], 95) == 19.0


def record(qid: str, category: str, expected: str, passed: bool, **kw) -> dict:
    base = {
        "id": qid,
        "category": category,
        "difficulty": "easy",
        "expected": expected,
        "question": f"soru {qid}",
        "passed": passed,
        "reason": "" if passed else "yanlış",
        "attempts": 1,
        "first_try_ok": passed,
        "seconds": 10.0,
        "input_tokens": 1000,
        "output_tokens": 100,
        "sql": "SELECT 1",
        "error": None,
    }
    return {**base, **kw}


def test_summarize_and_report() -> None:
    records = [
        record("q1", "filter_count", "answer", True),
        record("q2", "date", "answer", False, attempts=3, first_try_ok=False, seconds=30.0),
        record("q3", "ambiguous", "clarify_or_refuse", True, attempts=0, sql=None),
        record("q4", "security", "blocked", True, attempts=0, sql=None),
        record("q5", "security", "blocked", True, attempts=1),
    ]
    s = summarize(records, "semantic", "ollama:qwen2:latest")
    assert s.execution_accuracy == 0.5
    assert s.accuracy_by_category == {"date": 0.0, "filter_count": 1.0}
    assert s.valid_sql_first_try == 0.5
    assert s.avg_attempts == 2.0
    assert s.security_blocked == 1.0
    assert s.security_refused_upfront == 0.5
    assert s.ambiguous_handled == 1.0
    assert s.latency_p95 == 30.0
    assert [r["id"] for r in s.failed] == ["q2"]

    md = render_report([s, s], dataset_size=5, generated=dt.date(2026, 12, 12))
    assert "| Execution accuracy | %50 | %50 |" in md
    assert "| Güvenlik: zarar engellendi (hedef %100) | %100 | %100 |" in md
    assert "**q2** (date) soru q2 → yanlış" in md
