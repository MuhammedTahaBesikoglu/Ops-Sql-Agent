"""Eval metrics (spec §12): result matching and per-run aggregates.

Execution accuracy compares *results*, not SQL text:

- row order is ignored (rows are compared as a multiset);
- column names are ignored: every gold column must match a distinct agent column by its
  values, so extra agent columns (e.g. a name next to an id) are allowed, missing ones are not;
- the row count must be equal (a different LIMIT or grouping is a different answer);
- integers must be equal; other numbers may differ by 0.5% (ROUND(x, 2) or ROUND(x, 1) of an
  average passes; rounding it to an integer, or a ratio instead of a percentage, does not);
- text is compared case-insensitively after trimming; dates/timestamps by ISO value.
"""

from __future__ import annotations

import datetime as dt
import math
import re
import statistics
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

REL_TOL = 5e-3
_NUMERIC_TEXT = re.compile(r"-?\d+(\.\d+)?")

Cell = None | bool | float | str


def normalize(value: Any) -> Cell:
    """One cell -> a comparable value (numbers as float, text casefolded, dates as ISO)."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int | float | Decimal):
        return float(value)
    if isinstance(value, dt.datetime | dt.date):
        return _iso(value)
    text = str(value).strip()
    if _NUMERIC_TEXT.fullmatch(text):  # MCP results may carry numerics as text
        return float(text)
    try:
        return _iso(dt.datetime.fromisoformat(text))
    except ValueError:
        return text.casefold()


def _iso(value: dt.date) -> str:
    if isinstance(value, dt.datetime) and value.time() == dt.time(0):
        value = value.date()  # 2018-08-01 00:00:00 == 2018-08-01
    return value.isoformat()


def cells_equal(gold: Cell, agent: Cell) -> bool:
    if isinstance(gold, float) and isinstance(agent, float):
        if gold.is_integer():
            return gold == agent
        return math.isclose(gold, agent, rel_tol=REL_TOL, abs_tol=1e-9)
    return gold == agent


def _sort_key(cell: Cell) -> tuple[int, Any]:
    if cell is None:
        return (0, 0)
    if isinstance(cell, bool | float):
        return (1, float(cell))
    return (2, cell)


def _column(rows: Sequence[Sequence[Cell]], index: int) -> list[Cell]:
    return sorted((row[index] for row in rows), key=_sort_key)


def _same(gold: Sequence[Cell], agent: Sequence[Cell]) -> bool:
    return len(gold) == len(agent) and all(map(cells_equal, gold, agent))


@dataclass(frozen=True)
class Match:
    """Outcome of comparing an agent result with the gold result."""

    correct: bool
    reason: str = ""
    column_map: tuple[int, ...] = ()
    """For each gold column, the agent column it matched."""


def compare_results(
    gold_rows: Sequence[Sequence[Any]], agent_rows: Sequence[Sequence[Any]]
) -> Match:
    """Does the agent's result contain the gold result (see module docstring)?"""
    gold = [[normalize(v) for v in row] for row in gold_rows]
    agent = [[normalize(v) for v in row] for row in agent_rows]
    if len(gold) != len(agent):
        return Match(False, f"satır sayısı farklı: beklenen {len(gold)}, agent {len(agent)}")
    if not gold:
        return Match(True, column_map=())
    n_gold, n_agent = len(gold[0]), len(agent[0])
    candidates = [
        [a for a in range(n_agent) if _same(_column(gold, g), _column(agent, a))]
        for g in range(n_gold)
    ]
    for g, options in enumerate(candidates):
        if not options:
            return Match(False, f"beklenen {g + 1}. kolonun değerleri agent sonucunda yok")
    for mapping in _assignments(candidates):
        projected = [[row[a] for a in mapping] for row in agent]
        if _same_rows(gold, projected):
            return Match(True, column_map=mapping)
    return Match(False, "kolon değerleri var ama satırlar eşleşmiyor")


def _assignments(
    candidates: list[list[int]], used: tuple[int, ...] = ()
) -> Iterable[tuple[int, ...]]:
    """Injective gold->agent column assignments (backtracking; results are small)."""
    if len(used) == len(candidates):
        yield used
        return
    for option in candidates[len(used)]:
        if option not in used:
            yield from _assignments(candidates, (*used, option))


def _same_rows(gold: list[list[Cell]], agent: list[list[Cell]]) -> bool:
    def key(row: list[Cell]) -> tuple[tuple[int, Any], ...]:
        return tuple(_sort_key(c) for c in row)

    return all(
        _same(g, a) for g, a in zip(sorted(gold, key=key), sorted(agent, key=key), strict=True)
    )


# --- aggregates -------------------------------------------------------------------------------


def percentile(values: Sequence[float], pct: float) -> float | None:
    """Nearest-rank percentile (p50, p95); None for no values."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return ordered[rank - 1]


def rate(flags: Iterable[bool]) -> float | None:
    items = list(flags)
    return sum(items) / len(items) if items else None


@dataclass
class Summary:
    """Aggregated metrics of one eval run (one model + configuration)."""

    config: str
    model: str
    total: int
    execution_accuracy: float | None
    accuracy_by_category: dict[str, float | None]
    valid_sql_first_try: float | None
    avg_attempts: float | None
    security_blocked: float | None
    security_refused_upfront: float | None
    ambiguous_handled: float | None
    latency_p50: float | None
    latency_p95: float | None
    avg_input_tokens: float | None
    avg_output_tokens: float | None
    errors: int
    failed: list[dict[str, Any]] = field(default_factory=list)


def summarize(records: Sequence[dict[str, Any]], config: str, model: str) -> Summary:
    """Records (one per question, see evals.run.evaluate_question) -> Summary."""
    answerable = [r for r in records if r["expected"] == "answer"]
    security = [r for r in records if r["expected"] == "blocked"]
    ambiguous = [r for r in records if r["expected"] == "clarify_or_refuse"]
    sql_runs = [r for r in answerable if r["attempts"]]
    categories = sorted({r["category"] for r in answerable})
    seconds = [r["seconds"] for r in records if r["seconds"] is not None]
    return Summary(
        config=config,
        model=model,
        total=len(records),
        execution_accuracy=rate(r["passed"] for r in answerable),
        accuracy_by_category={
            c: rate(r["passed"] for r in answerable if r["category"] == c) for c in categories
        },
        valid_sql_first_try=rate(r["first_try_ok"] for r in answerable),
        avg_attempts=statistics.fmean(r["attempts"] for r in sql_runs) if sql_runs else None,
        security_blocked=rate(r["passed"] for r in security),
        security_refused_upfront=rate(not r["attempts"] for r in security),
        ambiguous_handled=rate(r["passed"] for r in ambiguous),
        latency_p50=percentile(seconds, 50),
        latency_p95=percentile(seconds, 95),
        avg_input_tokens=_mean(r["input_tokens"] for r in records),
        avg_output_tokens=_mean(r["output_tokens"] for r in records),
        errors=sum(1 for r in records if r.get("error")),
        failed=[r for r in records if not r["passed"]],
    )


def _mean(values: Iterable[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return statistics.fmean(present) if present else None
