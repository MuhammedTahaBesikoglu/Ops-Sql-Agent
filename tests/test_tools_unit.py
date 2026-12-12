"""Unit tests for tool helpers (no DB needed)."""

import datetime as dt
from decimal import Decimal

import pytest

from ops_sql_agent.mcp_server.tools import to_json_value


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        (5, 5),
        ("text", "text"),
        (Decimal("58.90"), 58.9),
        (Decimal("10"), 10),
        (dt.datetime(2018, 10, 17, 17, 30, 18), "2018-10-17T17:30:18"),
        (dt.date(2018, 1, 1), "2018-01-01"),
        (dt.timedelta(days=7, hours=2), "7 days, 2:00:00"),
        ([Decimal("1.5"), None], [1.5, None]),
        (b"\x00\x01", "AAE="),
    ],
)
def test_to_json_value(value: object, expected: object) -> None:
    assert to_json_value(value) == expected
