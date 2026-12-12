"""Tests for deterministic table-selection repair, using the real semantic layer."""

import pytest

from ops_sql_agent.agent.schema_selection import (
    connect_tables,
    invalid_join_conditions,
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


JOINS_FOR_CHECK = parse_relationships(
    [
        "olist.order_items.product_id = olist.products.product_id  (N:1)",
        "olist.order_reviews.order_id = olist.orders.order_id  (N:1)",
        "olist.orders.customer_id = olist.customers.customer_id  (1:1)",
        "olist.customers.customer_zip_code_prefix = olist.geolocation.geolocation_zip_code_prefix"
        "  (N:M, önce tekilleştir)",
    ]
)


@pytest.mark.parametrize(
    ("sql", "bad"),
    [
        (
            "SELECT 1 FROM olist.products p JOIN olist.order_reviews r "
            "ON p.product_id = r.order_id",
            ["p.product_id = r.order_id"],
        ),
        (
            "SELECT 1 FROM olist.customers c JOIN olist.geolocation g "
            "ON c.customer_id = g.geolocation_zip_code_prefix",
            ["c.customer_id = g.geolocation_zip_code_prefix"],
        ),
        # known relationship with different column names, either direction
        (
            "SELECT 1 FROM olist.geolocation g JOIN olist.customers c "
            "ON g.geolocation_zip_code_prefix = c.customer_zip_code_prefix",
            [],
        ),
        # same-name keys and non-column predicates are not judged
        (
            "SELECT 1 FROM olist.orders o JOIN olist.order_reviews r "
            "ON o.order_id = r.order_id AND r.review_score = 1",
            [],
        ),
        ("SELECT 1 FROM olist.orders o JOIN olist.customers USING (customer_id)", []),
        # CTE aliases are not judged
        (
            "WITH x AS (SELECT order_id AS k FROM olist.orders) "
            "SELECT 1 FROM x JOIN olist.orders o ON x.k = o.customer_id",
            [],
        ),
        ("SELEC broken", []),
    ],
)
def test_invalid_join_conditions(sql: str, bad: list[str]) -> None:
    assert invalid_join_conditions(sql, JOINS_FOR_CHECK) == bad


def test_no_relationships_means_no_check() -> None:
    sql = "SELECT 1 FROM olist.products p JOIN olist.order_reviews r ON p.product_id = r.order_id"
    assert invalid_join_conditions(sql, []) == []
