"""Check that every number in an LLM answer comes from the query result (or the question).

The answer prompt already forbids inventing numbers; this is the deterministic backstop. A
number in the answer is grounded if it matches, after rounding to 0-2 decimals or as a
percentage, a number found in the result cells, the row count, or the question text.
Turkish (1.234,5) and English (1,234.5) number formats are both understood.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from typing import Any

_NUMBER_RE = re.compile(r"(?<![\w])\d+(?:[.,]\d+)*")
_DATE_RE = re.compile(r"\d{1,2}\.\d{1,2}\.\d{4}")
"""Turkish dates (17.10.2018): each part is checked on its own."""
SMALL_INT_LIMIT = 10
"""Integers up to this ("ilk 3", "5 satıcı") are allowed without a source."""


def ungrounded_numbers(
    answer: str,
    result: dict[str, Any],
    question: str = "",
    known: Iterable[float] = (),
) -> list[str]:
    """Return the number tokens in `answer` that have no source.

    Sources: the result cells, the row count, the question text and `known` (constants the
    model legitimately saw in its prompt, e.g. the dataset years or the reference date).
    """
    allowed = [*_allowed_values(result, question), *(float(v) for v in known)]
    return [token for token in _NUMBER_RE.findall(answer) if not _grounded(token, allowed)]


def _grounded(token: str, allowed: list[float]) -> bool:
    if _DATE_RE.fullmatch(token):
        return all(_matches(float(part), allowed) for part in token.split("."))
    return any(_matches(candidate, allowed) for candidate in _interpretations(token))


def _allowed_values(result: dict[str, Any], question: str) -> list[float]:
    values: list[float] = [float(result.get("row_count", 0)), float(len(result.get("rows", [])))]
    for row in result.get("rows", []):
        for cell in row:
            values.extend(_numbers_in(cell))
    values.extend(v for token in _NUMBER_RE.findall(question) for v in _interpretations(token))
    return values


def _numbers_in(cell: Any) -> Iterable[float]:
    if isinstance(cell, bool) or cell is None:
        return []
    if isinstance(cell, int | float):
        return [float(cell)]
    # Strings: dates ("2018-08-01T00:00:00") and ids carry numbers too.
    return [v for token in _NUMBER_RE.findall(str(cell)) for v in _interpretations(token)]


def _interpretations(token: str) -> set[float]:
    """Possible numeric values of a token like '1.234,5', '1,234.5', '12,5' or '2018'."""
    candidates = {token, token.replace(".", "").replace(",", "."), token.replace(",", "")}
    values: set[float] = set()
    for c in candidates:
        try:
            values.add(float(c))
        except ValueError:
            continue
    return values


def _matches(x: float, allowed: list[float]) -> bool:
    if x.is_integer() and 0 <= x <= SMALL_INT_LIMIT:
        return True
    for v in allowed:
        for candidate in (v, v * 100):  # 0.1247 shown as %12,47
            if math.isclose(x, candidate, rel_tol=1e-9, abs_tol=1e-9):
                return True
            if any(math.isclose(x, round(candidate, d), abs_tol=1e-9) for d in (0, 1, 2)):
                return True
    return False
