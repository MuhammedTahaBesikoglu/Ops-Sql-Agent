"""Tests for deterministic table-selection repair, using the real semantic layer."""

import pytest

from ops_sql_agent.agent.schema_selection import (
    connect_tables,
    join_keys_text,
    parse_relationships,
    refine_selection,
)
from ops_sql_agent.config import get_settings
from ops_sql_agent.mcp_server.semantic import load_semantic_layer

SEMANTIC = load_semantic_layer(get_settings().semantic_schema_path)
JOINS = parse_relationships(SEMANTIC.relationships)
AVAILABLE = set(SEMANTIC.tables)


def test_parses_all_relationships_from_the_yaml() -> None:
    assert len(JOINS) == len(SEMANTIC.relationships)
    orders_customers = next(j for j in JOINS if j.right_table == "olist.customers")
    assert orders_customers.left_column == "customer_id"
    assert sum(j.many_to_many for j in JOINS) == 2  # the two geolocation joins


def test_reviews_and_products_get_the_order_items_bridge() -> None:
    tables = connect_tables(["olist.order_reviews", "olist.products"], JOINS)
    assert set(tables) == {
        "olist.order_reviews",
        "olist.products",
        "olist.orders",
        "olist.order_items",
    }


def test_already_connected_tables_are_unchanged() -> None:
    assert connect_tables(["olist.orders", "olist.customers"], JOINS) == [
        "olist.orders",
        "olist.customers",
    ]


@pytest.mark.parametrize(
    ("question", "chosen", "must_have", "must_not_have"),
    [
        (
            "Gecikme oranı eyalete göre nedir?",
            ["olist.orders", "olist.geolocation"],
            {"olist.orders", "olist.customers"},
            {"olist.geolocation"},
        ),
        (
            "Satıcıların eyaletlere göre dağılımı",
            ["olist.order_items"],
            {"olist.sellers"},
            {"olist.geolocation"},
        ),
        (
            "Müşteri ile satıcı arasındaki ortalama mesafe nedir?",
            ["olist.geolocation", "olist.customers"],
            {"olist.geolocation"},
            set(),
        ),
        ("Toplam kaç sipariş var?", ["olist.orders"], {"olist.orders"}, {"olist.customers"}),
    ],
)
def test_refine_selection(question, chosen, must_have, must_not_have) -> None:
    tables = set(refine_selection(question, chosen, AVAILABLE, JOINS))
    assert must_have <= tables
    assert not (must_not_have & tables)


def test_join_keys_text_lists_only_selected_pairs() -> None:
    text = join_keys_text(["olist.orders", "olist.customers"], JOINS)
    assert text == "- olist.orders.customer_id = olist.customers.customer_id (1:1)"
