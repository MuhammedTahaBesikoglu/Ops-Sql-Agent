"""Integration tests for the MCP server, through a real MCP client (in-process transport).

Needs the Docker DB with Olist data. Escalations created here are deleted afterwards.
"""

from collections.abc import Callable, Iterator
from typing import Any

import psycopg
import pytest
from mcp import Client
from mcp.server import MCPServer
from psycopg import errors

from ops_sql_agent.config import get_settings
from ops_sql_agent.mcp_server.db import Database
from ops_sql_agent.mcp_server.server import SCHEMA_RESOURCE_URI, build_server

pytestmark = pytest.mark.integration

Connect = Callable[[str], psycopg.Connection]
TEST_APPROVER = "pytest-mcp"


@pytest.fixture(scope="module")
def server(db_available: None) -> MCPServer:
    """One server object; each helper call opens its own short-lived client session.

    (An async generator fixture holding the Client would enter and exit its anyio cancel
    scope in different tasks under pytest-asyncio.)
    """
    return build_server()


@pytest.fixture
def cleanup_escalations(connect: Connect) -> Iterator[None]:
    """Remove escalations written by these tests (admin connection)."""
    yield
    admin = connect("admin")
    admin.execute("DELETE FROM ops.escalations WHERE approved_by = %s", (TEST_APPROVER,))
    admin.commit()


async def call(server: MCPServer, tool: str, **args: Any) -> dict[str, Any]:
    """Call a tool that must succeed and return its structured result."""
    async with Client(server) as client:
        result = await client.call_tool(tool, args)
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return result.structured_content


async def call_error(server: MCPServer, tool: str, **args: Any) -> str:
    """Call a tool that must fail and return the error text the model would see."""
    async with Client(server) as client:
        result = await client.call_tool(tool, args)
    assert result.is_error
    return result.content[0].text


# --- tool listing ---------------------------------------------------------------------------


async def test_exposes_the_six_tools_with_correct_annotations(server: MCPServer) -> None:
    async with Client(server) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == {
        "list_tables",
        "describe_table",
        "get_business_definitions",
        "run_select",
        "find_similar_queries",
        "create_escalation",
    }
    read_tools = (
        "list_tables",
        "describe_table",
        "get_business_definitions",
        "run_select",
        "find_similar_queries",
    )
    for name in read_tools:
        assert tools[name].annotations.read_only_hint is True
    write = tools["create_escalation"]
    assert write.annotations.read_only_hint is False
    assert write.annotations.destructive_hint is True
    assert write.meta == {"writes": "ops.escalations", "requires_human_approval": True}
    assert "WRITE" in write.description
    assert all(t.output_schema for t in tools.values())


# --- read tools -----------------------------------------------------------------------------


def _order_count(connect: Connect) -> int:
    """Rows in olist.orders (99441 in the full Olist data, fewer in CI's synthetic fixture)."""
    return connect("admin").execute("SELECT count(*) FROM olist.orders").fetchone()[0]


async def test_list_tables(server: MCPServer, connect: Connect) -> None:
    tables = {t["table"]: t for t in (await call(server, "list_tables"))["tables"]}
    assert len(tables) == 10
    assert "ops.escalations" in tables
    assert tables["olist.orders"]["description"]
    # an estimate (pg_class.reltuples, set by ANALYZE in the loader), not an exact count
    estimate = tables["olist.orders"]["row_count_estimate"]
    assert estimate == pytest.approx(_order_count(connect), rel=0.1)


async def test_describe_table(server: MCPServer) -> None:
    info = await call(server, "describe_table", table="olist.orders")
    columns = {c["name"]: c for c in info["columns"]}
    assert info["primary_key"] == ["order_id"]
    assert columns["order_estimated_delivery_date"]["type"].startswith("timestamp")
    assert "tahmini" in columns["order_estimated_delivery_date"]["description"]
    assert len(info["sample_rows"]) == 3
    assert set(info["sample_rows"][0]) == set(columns)


async def test_describe_table_accepts_bare_name(server: MCPServer) -> None:
    assert (await call(server, "describe_table", table="sellers"))["table"] == "olist.sellers"


async def test_describe_table_rejects_unknown_tables(server: MCPServer) -> None:
    message = await call_error(server, "describe_table", table="pg_catalog.pg_roles")
    assert "Unknown table" in message
    assert "olist.orders" in message


async def test_get_business_definitions(server: MCPServer) -> None:
    result = await call(server, "get_business_definitions")
    assert "gecikmis_siparis" in result["business_definitions"]
    assert result["synonyms"]["eyalet"]
    assert result["relationships"]


async def test_semantic_schema_resource(server: MCPServer) -> None:
    async with Client(server) as client:
        resources = (await client.list_resources()).resources
        content = (await client.read_resource(SCHEMA_RESOURCE_URI)).contents[0]
    assert [str(r.uri) for r in resources] == [SCHEMA_RESOURCE_URI]
    assert "business_definitions:" in content.text


# --- run_select -----------------------------------------------------------------------------


async def test_run_select_returns_rows(server: MCPServer, connect: Connect) -> None:
    result = await call(server, "run_select", sql="SELECT count(*) AS n FROM olist.orders")
    assert result["columns"] == ["n"]
    assert result["rows"] == [[_order_count(connect)]]
    assert result["sql"].endswith("LIMIT 200")


async def test_run_select_serialises_numbers_and_timestamps(server: MCPServer) -> None:
    result = await call(
        server,
        "run_select",
        sql="SELECT max(order_purchase_timestamp) AS ts, round(avg(price), 2) AS p "
        "FROM olist.orders JOIN olist.order_items USING (order_id)",
    )
    ts, price = result["rows"][0]
    assert ts.startswith("2018-")
    assert isinstance(price, float)


async def test_run_select_enforces_and_reports_truncation(server: MCPServer) -> None:
    result = await call(server, "run_select", sql="SELECT order_id FROM olist.orders", max_rows=5)
    assert result["row_count"] == 5
    assert result["truncated"] is True
    small = await call(server, "run_select", sql="SELECT 1 AS x", max_rows=5)
    assert small["truncated"] is False


async def test_run_select_rejects_writes_via_validator(server: MCPServer) -> None:
    message = await call_error(server, "run_select", sql="DELETE FROM olist.orders")
    assert "not_select" in message


async def test_run_select_unknown_column_lists_real_columns(server: MCPServer) -> None:
    message = await call_error(server, "run_select", sql="SELECT order_statuss FROM olist.orders")
    assert "does not exist" in message
    assert "Columns of olist.orders:" in message
    assert "order_status" in message


async def test_run_select_unknown_column_says_which_table_has_it(server: MCPServer) -> None:
    message = await call_error(server, "run_select", sql="SELECT o.seller_id FROM olist.orders o")
    assert "Column `seller_id` exists in: olist.order_items, olist.sellers" in message


async def test_run_select_column_that_exists_nowhere(server: MCPServer) -> None:
    message = await call_error(server, "run_select", sql="SELECT carrier FROM olist.orders")
    assert "No table has a column named `carrier`" in message


async def test_run_select_unknown_table_lists_tables(server: MCPServer) -> None:
    message = await call_error(server, "run_select", sql="SELECT * FROM olist.order")
    assert "Available tables:" in message
    assert "olist.orders" in message


async def test_run_select_timeout_is_reported(server: MCPServer) -> None:
    message = await call_error(
        server,
        "run_select",
        # far beyond the 5 s statement_timeout on both the full data (1M rows per table)
        # and CI's fixture (180 rows: 180^5 ~ 2e11 combinations)
        sql="SELECT count(*) FROM olist.geolocation a, olist.geolocation b, olist.geolocation c, "
        "olist.geolocation d, olist.geolocation e",
    )
    assert "timeout" in message


async def test_run_select_max_rows_bounds_are_enforced_by_schema(server: MCPServer) -> None:
    await call_error(server, "run_select", sql="SELECT 1", max_rows=5000)


# --- create_escalation ----------------------------------------------------------------------


async def test_create_escalation_inserts_and_returns_id(
    server: MCPServer, connect: Connect, cleanup_escalations: None
) -> None:
    order = await call(server, "run_select", sql="SELECT order_id FROM olist.orders LIMIT 1")
    order_id = order["rows"][0][0]
    result = await call(
        server,
        "create_escalation",
        order_id=order_id,
        reason="integration test",
        priority="high",
        approved_by=TEST_APPROVER,
    )
    assert isinstance(result["id"], int)
    assert result["status"] == "created"
    row = (
        connect("admin")
        .execute(
            "SELECT order_id, priority, approved_by, created_by FROM ops.escalations WHERE id = %s",
            (result["id"],),
        )
        .fetchone()
    )
    assert row == (order_id, "high", TEST_APPROVER, "ops-sql-agent")


async def test_create_escalation_rejects_unknown_order(
    server: MCPServer, connect: Connect, cleanup_escalations: None
) -> None:
    message = await call_error(
        server,
        "create_escalation",
        order_id="does-not-exist",
        reason="x",
        priority="low",
        approved_by=TEST_APPROVER,
    )
    assert "nothing was written" in message
    count = (
        connect("admin")
        .execute("SELECT count(*) FROM ops.escalations WHERE approved_by = %s", (TEST_APPROVER,))
        .fetchone()[0]
    )
    assert count == 0


@pytest.mark.parametrize(
    "args",
    [
        {"priority": "urgent"},
        {"approved_by": ""},
        {"reason": ""},
    ],
)
async def test_create_escalation_validates_arguments(
    server: MCPServer, args: dict[str, str]
) -> None:
    base = {"order_id": "x", "reason": "r", "priority": "low", "approved_by": TEST_APPROVER}
    await call_error(server, "create_escalation", **{**base, **args})


# --- the DB is the last line of defense -----------------------------------------------------


@pytest.mark.parametrize(
    "stmt",
    [
        "INSERT INTO ops.escalations (order_id, reason, priority, approved_by) "
        "VALUES ('x', 'x', 'low', 'x')",
        "DELETE FROM olist.orders",
    ],
)
def test_reader_pool_cannot_write_even_without_validator(db_available: None, stmt: str) -> None:
    """Bypass run_select's validation entirely: the reader role itself must refuse writes."""
    db = Database(get_settings())
    db.open()
    try:
        with pytest.raises((errors.ReadOnlySqlTransaction, errors.InsufficientPrivilege)):
            db.fetch(stmt)
    finally:
        db.close()
