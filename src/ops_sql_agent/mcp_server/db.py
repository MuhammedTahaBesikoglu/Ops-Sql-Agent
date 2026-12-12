"""Database access for the MCP server: one connection pool per least-privilege role.

* `reader` pool connects as `agent_reader` (SELECT only, read-only transactions, 5 s timeout)
* `writer` pool connects as `agent_writer` (INSERT on ops.escalations only)

The admin account is never used here.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Literal

import psycopg
from psycopg import sql
from psycopg_pool import ConnectionPool

from ops_sql_agent.config import Settings

log = logging.getLogger(__name__)

Role = Literal["reader", "writer"]
APPLICATION_NAME = "ops-sql-agent-mcp"


@dataclass(frozen=True)
class QueryResult:
    """Raw rows from the database plus column names."""

    columns: list[str]
    rows: list[tuple[Any, ...]]


def build_conninfo(settings: Settings, role: Role) -> str:
    """libpq connection string for one of the agent roles."""
    user, password = {
        "reader": ("agent_reader", settings.agent_reader_password),
        "writer": ("agent_writer", settings.agent_writer_password),
    }[role]
    return psycopg.conninfo.make_conninfo(
        host=settings.postgres_host,
        port=settings.postgres_port,
        dbname=settings.postgres_db,
        user=user,
        password=password.get_secret_value(),
        application_name=f"{APPLICATION_NAME}-{role}",
        connect_timeout=5,
    )


class Database:
    """Owns the reader/writer pools. Call `open()` at startup and `close()` at shutdown."""

    def __init__(self, settings: Settings, pool_timeout: float = 10.0) -> None:
        self._pools: dict[Role, ConnectionPool] = {
            role: ConnectionPool(
                build_conninfo(settings, role),
                min_size=1 if role == "reader" else 0,
                max_size=4 if role == "reader" else 2,
                timeout=pool_timeout,
                open=False,
                name=f"{APPLICATION_NAME}-{role}",
                check=ConnectionPool.check_connection,
            )
            for role in ("reader", "writer")
        }

    def open(self) -> None:
        """Start the pools without blocking: the server starts even if the DB is still down."""
        for pool in self._pools.values():
            pool.open(wait=False)

    def close(self) -> None:
        """Close all pooled connections."""
        for pool in self._pools.values():
            pool.close()

    def fetch(
        self, query: str | sql.Composable, params: tuple[Any, ...] | dict[str, Any] | None = None
    ) -> QueryResult:
        """Run a query as `agent_reader` and return all rows (callers bound the row count)."""
        with self._pools["reader"].connection() as conn, conn.cursor() as cur:
            cur.execute(query, params)
            columns = [d.name for d in cur.description] if cur.description else []
            rows = cur.fetchall() if cur.description else []
            conn.rollback()  # read-only: never keep anything open
        return QueryResult(columns=columns, rows=rows)

    def insert_escalation(self, order_id: str, reason: str, priority: str, approved_by: str) -> int:
        """Insert one row into ops.escalations as `agent_writer` and return its id."""
        with self._pools["writer"].connection() as conn:
            row = conn.execute(
                "INSERT INTO ops.escalations (order_id, reason, priority, approved_by) "
                "VALUES (%s, %s, %s, %s) RETURNING id",
                (order_id, reason, priority, approved_by),
            ).fetchone()
            conn.commit()
        if row is None:  # pragma: no cover - INSERT ... RETURNING always returns a row
            raise RuntimeError("INSERT returned no id")
        return int(row[0])

    def ping(self) -> bool:
        """True if the reader role can reach the database."""
        try:
            self.fetch("SELECT 1")
        except Exception:  # noqa: BLE001 - health check reports, never raises
            log.warning("database ping failed", exc_info=True)
            return False
        return True
