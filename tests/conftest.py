"""Shared fixtures. DB-backed tests are skipped when the database is unreachable."""

import os
from collections.abc import Callable, Iterator

# Few-shot off by default: tests must not depend on a local embedding server (Ollama). The
# few-shot tests turn it on explicitly with a deterministic fake embedder.
os.environ.setdefault("FEW_SHOT_K", "0")

import psycopg  # noqa: E402
import pytest  # noqa: E402

from ops_sql_agent.config import get_settings  # noqa: E402


def _conninfo(user: str, password: str) -> str:
    s = get_settings()
    return psycopg.conninfo.make_conninfo(
        host=s.postgres_host,
        port=s.postgres_port,
        dbname=s.postgres_db,
        user=user,
        password=password,
        connect_timeout=3,
    )


@pytest.fixture(scope="session")
def db_available() -> None:
    """Skip the test if the admin user cannot connect (e.g. Docker DB not running)."""
    s = get_settings()
    try:
        with psycopg.connect(
            _conninfo(s.postgres_admin_user, s.postgres_admin_password.get_secret_value())
        ):
            pass
    except psycopg.OperationalError as exc:
        pytest.skip(f"database not reachable: {exc}")


@pytest.fixture
def connect(db_available: None) -> Iterator[Callable[[str], psycopg.Connection]]:
    """Factory: connect('reader' | 'writer' | 'state' | 'admin'); closed afterwards."""
    s = get_settings()
    credentials = {
        "reader": ("agent_reader", s.agent_reader_password.get_secret_value()),
        "writer": ("agent_writer", s.agent_writer_password.get_secret_value()),
        "state": ("agent_state", s.agent_state_password.get_secret_value()),
        "admin": (s.postgres_admin_user, s.postgres_admin_password.get_secret_value()),
    }
    opened: list[psycopg.Connection] = []

    def _connect(who: str) -> psycopg.Connection:
        conn = psycopg.connect(_conninfo(*credentials[who]))
        opened.append(conn)
        return conn

    yield _connect
    for conn in opened:
        conn.rollback()
        conn.close()
