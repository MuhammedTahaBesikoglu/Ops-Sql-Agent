"""Prompt helpers: precomputed date ranges and schema context layout."""

import datetime as dt

from ops_sql_agent.agent.prompts import (
    SQL_SYSTEM,
    build_schema_context,
    date_hints,
    date_ranges,
)

D = dt.date


def test_date_ranges_from_reference_date() -> None:
    r = date_ranges(D(2018, 10, 17))
    assert r["geçen ay"] == (D(2018, 9, 1), D(2018, 10, 1))
    assert r["bu ay"] == (D(2018, 10, 1), D(2018, 11, 1))
    assert r["bu yıl"] == (D(2018, 1, 1), D(2019, 1, 1))
    assert r["geçen yıl"] == (D(2017, 1, 1), D(2018, 1, 1))
    assert r["son 30 gün"] == (D(2018, 9, 18), D(2018, 10, 18))
    assert r["son 7 gün"] == (D(2018, 10, 11), D(2018, 10, 18))


def test_date_ranges_cross_year_boundaries() -> None:
    jan = date_ranges(D(2018, 1, 5))
    assert jan["geçen ay"] == (D(2017, 12, 1), D(2018, 1, 1))
    dec = date_ranges(D(2017, 12, 31))
    assert dec["bu ay"] == (D(2017, 12, 1), D(2018, 1, 1))


def test_date_hints_text() -> None:
    text = date_hints(D(2018, 10, 17))
    assert "- geçen ay: '2018-09-01' <= kolon < '2018-10-01'" in text
    assert "TAKVİM" in text
    assert "referans tarihi yok" in date_hints(None)


def test_sql_system_formats_with_all_placeholders() -> None:
    text = SQL_SYSTEM.format(reference_date="2018-10-17", date_hints="- x", schema_context="S")
    assert "2018-10-17" in text
    assert text.rstrip().endswith("S")


TABLE = {"table": "olist.orders", "columns": [{"name": "order_id", "type": "text"}]}
DEFS = {"business_definitions": {}, "relationships": ["olist.a.x = olist.b.y  (N:1)"]}


def test_join_keys_come_first_and_replace_relationships() -> None:
    ctx = build_schema_context([TABLE], DEFS, join_keys="- olist.orders.a = olist.b.a (N:1)")
    assert ctx.startswith("### JOIN anahtarları")
    assert "### İlişkiler" not in ctx


def test_without_join_keys_relationships_are_listed() -> None:
    ctx = build_schema_context([TABLE], DEFS)
    assert ctx.startswith("### olist.orders")
    assert "### İlişkiler" in ctx
