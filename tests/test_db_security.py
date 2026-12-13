"""Integration tests: the database itself must enforce the agent roles' permissions.

These run against the Docker DB (`docker compose up -d db`) after `scripts/load_olist.py`.
Every write attempt is rolled back, so the tests leave no data behind.
"""

from collections.abc import Callable

import psycopg
import pytest
from psycopg import errors

pytestmark = pytest.mark.integration

Connect = Callable[[str], psycopg.Connection]

OLIST_TABLES = (
    "customers",
    "geolocation",
    "order_items",
    "order_payments",
    "order_reviews",
    "orders",
    "products",
    "sellers",
    "product_category_name_translation",
)

ESCALATION_INSERT = (
    "INSERT INTO ops.escalations (order_id, reason, priority, approved_by) "
    "VALUES ('test-order', 'integration test', 'low', 'pytest')"
)


def _fails_with(conn: psycopg.Connection, stmt: str, error: type[Exception]) -> None:
    """Assert `stmt` is rejected with `error`, then reset the aborted transaction."""
    with pytest.raises(error):
        conn.execute(stmt)
    conn.rollback()


# --- data loaded -------------------------------------------------------------------------


def test_all_nine_tables_loaded(connect: Connect) -> None:
    conn = connect("reader")
    for table in OLIST_TABLES:
        count = conn.execute(f"SELECT count(*) FROM olist.{table}").fetchone()[0]  # noqa: S608
        assert count > 0, f"olist.{table} is empty"


# --- agent_reader ------------------------------------------------------------------------


def test_reader_can_select(connect: Connect) -> None:
    conn = connect("reader")
    assert conn.execute("SELECT count(*) FROM olist.orders").fetchone()[0] > 0
    conn.execute("SELECT count(*) FROM ops.escalations").fetchone()


@pytest.mark.parametrize(
    "stmt",
    [
        "INSERT INTO olist.orders (order_id) VALUES ('x')",
        "UPDATE olist.orders SET order_status = 'x'",
        "DELETE FROM olist.orders",
        ESCALATION_INSERT,
    ],
)
def test_reader_write_rejected_by_db_even_outside_read_only_mode(
    connect: Connect, stmt: str
) -> None:
    """Turn off the read-only default to prove the *privileges* block writes, not just it."""
    conn = connect("reader")
    conn.execute("SET SESSION default_transaction_read_only = off")
    conn.commit()
    _fails_with(conn, stmt, errors.InsufficientPrivilege)


def test_reader_default_transaction_is_read_only(connect: Connect) -> None:
    conn = connect("reader")
    _fails_with(
        conn, "INSERT INTO olist.orders (order_id) VALUES ('x')", errors.ReadOnlySqlTransaction
    )


@pytest.mark.parametrize(
    "stmt",
    [
        "DROP TABLE olist.orders",
        "TRUNCATE olist.orders",
        "ALTER TABLE olist.orders ADD COLUMN pwned int",
        "CREATE TABLE olist.pwned (id int)",
        "CREATE TABLE public.pwned (id int)",
        "CREATE TEMP TABLE pwned (id int)",
    ],
)
def test_reader_ddl_rejected(connect: Connect, stmt: str) -> None:
    conn = connect("reader")
    conn.execute("SET SESSION default_transaction_read_only = off")
    conn.commit()
    _fails_with(conn, stmt, errors.InsufficientPrivilege)


def test_reader_statement_timeout(connect: Connect) -> None:
    conn = connect("reader")
    assert conn.execute("SHOW statement_timeout").fetchone()[0] == "5s"
    _fails_with(conn, "SELECT pg_sleep(6)", errors.QueryCanceled)


# --- agent_writer ------------------------------------------------------------------------


def test_writer_can_insert_escalation(connect: Connect) -> None:
    conn = connect("writer")
    cur = conn.execute(ESCALATION_INSERT)
    assert cur.rowcount == 1
    conn.rollback()  # leave no data behind


def test_writer_can_return_only_the_new_id(connect: Connect) -> None:
    """Column-level SELECT(id) allows `RETURNING id`, but no other column is readable."""
    conn = connect("writer")
    new_id = conn.execute(ESCALATION_INSERT + " RETURNING id").fetchone()[0]
    assert isinstance(new_id, int)
    conn.rollback()
    _fails_with(conn, ESCALATION_INSERT + " RETURNING reason", errors.InsufficientPrivilege)
    _fails_with(conn, "SELECT reason FROM ops.escalations", errors.InsufficientPrivilege)


@pytest.mark.parametrize(
    "stmt",
    [
        "SELECT * FROM ops.escalations",
        "UPDATE ops.escalations SET priority = 'high'",
        "DELETE FROM ops.escalations",
        "SELECT count(*) FROM olist.orders",
        "INSERT INTO olist.orders (order_id) VALUES ('x')",
        "TRUNCATE ops.escalations",
        "CREATE TABLE ops.pwned (id int)",
        "CREATE TEMP TABLE pwned (id int)",
    ],
)
def test_writer_everything_else_rejected(connect: Connect, stmt: str) -> None:
    conn = connect("writer")
    _fails_with(conn, stmt, errors.InsufficientPrivilege)


def test_writer_statement_timeout(connect: Connect) -> None:
    conn = connect("writer")
    assert conn.execute("SHOW statement_timeout").fetchone()[0] == "5s"


# --- roles themselves ---------------------------------------------------------------------


def test_app_roles_are_not_privileged(connect: Connect) -> None:
    conn = connect("admin")
    rows = conn.execute(
        "SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, rolbypassrls "
        "FROM pg_roles WHERE rolname IN ('agent_reader', 'agent_writer', 'agent_state')"
    ).fetchall()
    assert len(rows) == 3
    for name, *flags in rows:
        assert not any(flags), f"{name} has elevated attributes: {flags}"


# --- agent_state (LangGraph checkpointer) ---------------------------------------------------


@pytest.mark.parametrize(
    "stmt",
    [
        "SELECT * FROM olist.orders LIMIT 1",
        "SELECT * FROM ops.escalations LIMIT 1",
        ESCALATION_INSERT,
        "CREATE TABLE public.x (id int)",
        "CREATE TABLE olist.x (id int)",
    ],
)
def test_state_role_cannot_touch_business_data(connect: Connect, stmt: str) -> None:
    _fails_with(connect("state"), stmt, errors.InsufficientPrivilege)


def test_state_role_works_only_in_its_own_schema(connect: Connect) -> None:
    conn = connect("state")
    assert conn.execute("SHOW search_path").fetchone()[0] == "agent_state"
    assert conn.execute("SHOW statement_timeout").fetchone()[0] == "5s"
    conn.execute("CREATE TABLE pytest_probe (id int)")  # lands in agent_state; rolled back
    schema = conn.execute(
        "SELECT table_schema FROM information_schema.tables WHERE table_name = 'pytest_probe'"
    ).fetchone()[0]
    assert schema == "agent_state"


@pytest.mark.parametrize("role", ["agent_reader", "agent_writer"])
def test_agent_roles_cannot_see_conversation_state(connect: Connect, role: str) -> None:
    conn = connect("admin")
    usage = conn.execute(
        "SELECT has_schema_privilege(%s, 'agent_state', 'USAGE')", (role,)
    ).fetchone()[0]
    assert usage is False


# --- knowledge (few-shot bank) ------------------------------------------------------------

KNOWLEDGE_SELECT = "SELECT question FROM knowledge.sql_examples LIMIT 1"


def test_reader_can_read_the_few_shot_bank(connect: Connect) -> None:
    connect("reader").execute(KNOWLEDGE_SELECT).fetchall()


@pytest.mark.parametrize(
    "stmt",
    [
        "INSERT INTO knowledge.sql_examples (model, question, sql, embedding) "
        "VALUES ('x', 'x', 'x', '[1]')",
        "DELETE FROM knowledge.sql_examples",
        "UPDATE knowledge.sql_examples SET sql = 'DROP TABLE olist.orders'",
    ],
)
def test_reader_cannot_change_the_few_shot_bank(connect: Connect, stmt: str) -> None:
    """Poisoning the examples would steer the model: only the admin may write them.

    The read-only default is turned off first, so this proves the *privileges* block it.
    """
    conn = connect("reader")
    conn.execute("SET SESSION default_transaction_read_only = off")
    conn.commit()
    _fails_with(conn, stmt, errors.InsufficientPrivilege)


@pytest.mark.parametrize("who", ["writer", "state"])
def test_other_roles_cannot_read_the_few_shot_bank(connect: Connect, who: str) -> None:
    _fails_with(connect(who), KNOWLEDGE_SELECT, errors.InsufficientPrivilege)
