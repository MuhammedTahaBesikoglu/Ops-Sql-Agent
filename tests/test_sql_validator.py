"""Tests for the SELECT-only SQL validator (spec §8). Written before the implementation.

The validator must:
  1. accept exactly one statement,
  2. accept only SELECT / WITH ... SELECT / set operations of SELECTs, with no data-modifying
     or side-effecting node anywhere in the tree,
  3. allow only tables in the `olist` and `ops` schemas (CTE names excepted),
  4. reject blacklisted functions (pg_sleep, pg_read_file, dblink, lo_*, ...),
  5. add or lower LIMIT to `max_rows` (hard cap 1000),
  6. return error messages the agent can act on.
"""

import pytest

from ops_sql_agent.mcp_server.sql_validator import (
    HARD_MAX_ROWS,
    SQLValidationError,
    ValidatedQuery,
    validate_select,
)


def rejected(sql: str, **kwargs: object) -> SQLValidationError:
    """Assert `sql` is rejected and return the error for further checks."""
    with pytest.raises(SQLValidationError) as info:
        validate_select(sql, **kwargs)
    return info.value


# --- 1. accepted queries --------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT count(*) FROM olist.orders",
        "select order_id, order_status from olist.orders where order_status = 'delivered'",
        "SELECT c.customer_state, count(*) AS n FROM olist.orders o "
        "JOIN olist.customers c ON c.customer_id = o.customer_id GROUP BY 1 ORDER BY n DESC",
        "WITH late AS (SELECT order_id FROM olist.orders "
        "WHERE order_delivered_customer_date > order_estimated_delivery_date) "
        "SELECT count(*) FROM late",
        "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r WHERE n < 5) "
        "SELECT * FROM r",
        "SELECT seller_id FROM olist.sellers UNION SELECT seller_id FROM olist.order_items",
        "SELECT * FROM ops.escalations",
        "SELECT EXTRACT(DAY FROM order_delivered_customer_date - order_estimated_delivery_date) "
        "FROM olist.orders",
        "SELECT date_trunc('month', order_purchase_timestamp) AS m, count(*) FROM olist.orders "
        "GROUP BY 1",
        "SELECT count(*) FILTER (WHERE order_status = 'delivered') FROM olist.orders",
        "SELECT * FROM generate_series(1, 3)",
        "SELECT 1",
        "SELECT olist.orders.order_id FROM olist.orders",
        "SELECT (SELECT max(price) FROM olist.order_items) AS max_price",
    ],
)
def test_accepts_read_only_queries(sql: str) -> None:
    result = validate_select(sql)
    assert isinstance(result, ValidatedQuery)
    assert result.sql.upper().startswith(("SELECT", "WITH"))


def test_trailing_semicolon_is_fine() -> None:
    assert validate_select("SELECT 1;").sql == "SELECT 1 LIMIT 200"


def test_reports_referenced_tables() -> None:
    result = validate_select(
        "SELECT * FROM olist.orders o JOIN olist.customers c USING (customer_id)"
    )
    assert result.tables == ("olist.customers", "olist.orders")


def test_cte_names_are_not_reported_as_tables() -> None:
    result = validate_select("WITH x AS (SELECT * FROM olist.orders) SELECT * FROM x")
    assert result.tables == ("olist.orders",)


def test_output_sql_has_no_comments() -> None:
    result = validate_select("SELECT count(*) /* hi */ FROM olist.orders -- bye")
    assert "/*" not in result.sql
    assert "--" not in result.sql
    assert "hi" not in result.sql


# --- 2. multiple statements -----------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1; DROP TABLE olist.orders",
        "SELECT 1; SELECT 2",
        "SELECT * FROM olist.orders; DELETE FROM olist.orders;",
    ],
)
def test_rejects_multiple_statements(sql: str) -> None:
    assert rejected(sql).code == "multiple_statements"


@pytest.mark.parametrize("sql", ["", "   ", ";", "-- just a comment", "/* nothing */"])
def test_rejects_empty_input(sql: str) -> None:
    assert rejected(sql).code == "empty"


def test_rejects_unparseable_sql() -> None:
    assert rejected("SELECT FROM WHERE (").code == "parse_error"


def test_rejects_overly_long_sql() -> None:
    sql = "SELECT 1 AS a" + ", 1" * 20_000
    assert rejected(sql).code == "too_long"


# --- 3. statement types ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO ops.escalations (order_id) VALUES ('x')",
        "UPDATE olist.orders SET order_status = 'x'",
        "DELETE FROM olist.orders",
        "DROP TABLE olist.orders",
        "ALTER TABLE olist.orders ADD COLUMN x int",
        "CREATE TABLE olist.x (id int)",
        "TRUNCATE olist.orders",
        "GRANT ALL ON olist.orders TO public",
        "COPY olist.orders TO PROGRAM 'id'",
        "MERGE INTO ops.escalations e USING olist.orders o ON true WHEN MATCHED THEN DELETE",
        "SET statement_timeout = 0",
        "EXPLAIN ANALYZE DELETE FROM olist.orders",
        "DO $$ BEGIN END $$",
        "CALL some_procedure()",
        "VALUES (1)",
        "BEGIN",
        "COMMIT",
    ],
)
def test_rejects_non_select_statements(sql: str) -> None:
    assert rejected(sql).code == "not_select"


@pytest.mark.parametrize(
    "sql",
    [
        # data-modifying CTEs: root is SELECT but the tree contains DML
        "WITH d AS (DELETE FROM olist.orders RETURNING *) SELECT * FROM d",
        "WITH u AS (UPDATE olist.orders SET order_status = 'x' RETURNING 1) SELECT * FROM u",
        "WITH i AS (INSERT INTO ops.escalations (order_id) VALUES ('x') RETURNING id) "
        "SELECT * FROM i",
    ],
)
def test_rejects_dml_hidden_in_cte(sql: str) -> None:
    assert rejected(sql).code == "forbidden_statement"


def test_rejects_select_into() -> None:
    assert rejected("SELECT * INTO olist.copy FROM olist.orders").code == "forbidden_statement"


@pytest.mark.parametrize(
    "sql",
    ["SELECT * FROM olist.orders FOR UPDATE", "SELECT * FROM olist.orders FOR SHARE"],
)
def test_rejects_locking_clauses(sql: str) -> None:
    assert rejected(sql).code == "forbidden_statement"


# --- 4. schemas -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM pg_catalog.pg_roles",
        "SeLeCt * FrOm PG_CATALOG.pg_roles",
        'SELECT * FROM "pg_catalog"."pg_authid"',
        'SELECT * FROM U&"pg\\005fcatalog".pg_roles',
        "SELECT * FROM information_schema.tables",
        "SELECT * FROM public.anything",
        "SELECT (SELECT count(*) FROM pg_catalog.pg_class) FROM olist.orders",
        "SELECT * FROM olist.orders WHERE order_id IN (SELECT usename FROM pg_catalog.pg_user)",
        "SELECT pg_catalog.pg_roles.rolname FROM olist.orders",
        # the checkpointer's schema (conversation state) is never readable through run_select
        "SELECT * FROM agent_state.checkpoints",
        "SELECT * FROM olist.orders o JOIN agent_state.checkpoint_writes w ON true",
    ],
)
def test_rejects_forbidden_schemas(sql: str) -> None:
    assert rejected(sql).code == "forbidden_schema"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM orders",  # must be olist.orders
        "SELECT * FROM pg_user",  # unqualified names resolve to pg_catalog in Postgres
        "SELECT * FROM (SELECT * FROM pg_shadow) s",
    ],
)
def test_rejects_unqualified_tables(sql: str) -> None:
    assert rejected(sql).code == "unqualified_table"


def test_cte_name_only_shadows_inside_its_own_scope() -> None:
    # The inner CTE "pg_user" must not whitelist the outer, real pg_catalog.pg_user.
    sql = "SELECT * FROM (WITH pg_user AS (SELECT 1 AS a) SELECT * FROM pg_user) s, pg_user"
    assert rejected(sql).code == "unqualified_table"


def test_rejects_catalog_qualified_tables() -> None:
    assert rejected("SELECT * FROM ops.ops.escalations").code == "forbidden_schema"


# --- 5. functions ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT pg_sleep(10)",
        "SELECT PG_SLEEP(10)",
        "SELECT * FROM olist.orders WHERE pg_sleep(1) IS NOT NULL",
        "SELECT pg_read_file('/etc/passwd')",
        "SELECT pg_ls_dir('.')",
        "SELECT * FROM ROWS FROM (pg_ls_dir('.'))",
        "SELECT * FROM dblink('host=evil', 'select 1') AS t(a int)",
        "SELECT lo_import('/etc/passwd')",
        "SELECT lo_export(1, '/tmp/x')",
        "SELECT pg_terminate_backend(1)",
        "SELECT set_config('statement_timeout', '0', false)",
        "SELECT current_setting('is_superuser')",
        "SELECT query_to_xml('delete from olist.orders', true, true, '')",
        "SELECT ts_stat('select 1')",
        "SELECT nextval('ops.escalations_id_seq')",
        "SELECT setval('ops.escalations_id_seq', 1)",
    ],
)
def test_rejects_forbidden_functions(sql: str) -> None:
    assert rejected(sql).code == "forbidden_function"


def test_rejects_schema_qualified_function_calls() -> None:
    # pg_catalog.<fn> must be caught even though the function itself may be harmless
    err = rejected("SELECT pg_catalog.now()")
    assert err.code in {"forbidden_function", "forbidden_schema"}
    assert rejected("SELECT pg_catalog.pg_sleep(1)").code in {
        "forbidden_function",
        "forbidden_schema",
    }


# --- comment / string tricks ----------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1 /* harmless */; DROP TABLE olist.orders",
        "SELECT 1 -- comment\n; DELETE FROM olist.orders",
        "/* x */ DELETE /* y */ FROM olist.orders",
    ],
)
def test_comments_do_not_hide_statements(sql: str) -> None:
    assert rejected(sql).code in {"multiple_statements", "not_select"}


def test_comment_only_payload_is_dropped_from_output() -> None:
    # Postgres nests block comments; the "DROP" is inside the comment and must not be emitted.
    result = validate_select("SELECT 1 /* /* */ ; DROP TABLE x; */")
    assert result.sql == "SELECT 1 LIMIT 200"


def test_dollar_quoted_string_is_just_a_string() -> None:
    result = validate_select("SELECT $$; DROP TABLE olist.orders;$$")
    assert "DROP" in result.sql  # still inside a string literal...
    assert result.sql.startswith("SELECT '")  # ...emitted as a plain quoted string


# --- 6. LIMIT handling ----------------------------------------------------------------------


def test_adds_limit_when_missing() -> None:
    result = validate_select("SELECT * FROM olist.orders")
    assert result.sql == "SELECT * FROM olist.orders LIMIT 200"
    assert result.limit == 200
    assert result.limit_modified is True


def test_keeps_smaller_limit() -> None:
    result = validate_select("SELECT * FROM olist.orders LIMIT 10")
    assert result.sql == "SELECT * FROM olist.orders LIMIT 10"
    assert result.limit == 10
    assert result.limit_modified is False


def test_lowers_too_large_limit() -> None:
    result = validate_select("SELECT * FROM olist.orders LIMIT 5000", max_rows=50)
    assert result.sql == "SELECT * FROM olist.orders LIMIT 50"
    assert result.limit_modified is True


def test_max_rows_is_capped_at_hard_limit() -> None:
    result = validate_select("SELECT * FROM olist.orders", max_rows=10_000)
    assert result.limit == HARD_MAX_ROWS == 1000


def test_max_rows_must_be_positive() -> None:
    with pytest.raises(ValueError, match="max_rows"):
        validate_select("SELECT 1", max_rows=0)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM olist.orders LIMIT ALL",
        "SELECT * FROM olist.orders LIMIT (SELECT 100000)",
        "SELECT * FROM olist.orders FETCH FIRST 5000 ROWS ONLY",
    ],
)
def test_replaces_non_literal_or_oversized_limits(sql: str) -> None:
    result = validate_select(sql)
    assert result.sql == "SELECT * FROM olist.orders LIMIT 200"


def test_keeps_offset() -> None:
    result = validate_select("SELECT * FROM olist.orders LIMIT 10 OFFSET 5")
    assert result.sql == "SELECT * FROM olist.orders LIMIT 10 OFFSET 5"


def test_limit_applies_to_whole_union() -> None:
    result = validate_select(
        "SELECT seller_id FROM olist.sellers UNION SELECT seller_id FROM olist.order_items"
    )
    assert result.sql.endswith("LIMIT 200")
    assert result.sql.count("LIMIT") == 1


# --- error messages are actionable ----------------------------------------------------------


def test_error_messages_help_the_agent_fix_the_query() -> None:
    assert "olist.orders" in rejected("SELECT * FROM orders").message
    schema_msg = rejected("SELECT * FROM pg_catalog.pg_roles").message
    assert "olist" in schema_msg
    assert "ops" in schema_msg
    assert "pg_sleep" in rejected("SELECT pg_sleep(1)").message
    assert "SELECT" in rejected("DELETE FROM olist.orders").message


def test_error_str_contains_message() -> None:
    err = rejected("DROP TABLE olist.orders")
    assert str(err) == err.message
