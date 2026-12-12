"""Durable LangGraph checkpointer on Postgres (pending approvals survive restarts).

Why not `AsyncPostgresSaver`: psycopg's async mode refuses Windows' default ProactorEventLoop,
and that loop is the one that can spawn the stdio MCP server subprocess. So we use the sync
`PostgresSaver` (thread-safe: it serialises access with a lock) and run its calls in a worker
thread. Works the same on every OS and event loop.

The checkpointer connects as `agent_state`, a role that owns only the `agent_state` schema and
cannot see olist/ops (db/init/04_agent_state.sql). Business data still flows only through MCP.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import psycopg
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
)
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from ops_sql_agent.config import Settings

STATE_ROLE = "agent_state"


class ThreadedPostgresSaver(PostgresSaver):
    """`PostgresSaver` whose async API runs the sync implementation in a worker thread."""

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        return await asyncio.to_thread(self.get_tuple, config)

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,  # noqa: A002 - name fixed by the base class
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        items = await asyncio.to_thread(
            lambda: list(self.list(config, filter=filter, before=before, limit=limit))
        )
        for item in items:
            yield item

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        return await asyncio.to_thread(self.put, config, checkpoint, metadata, new_versions)

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        await asyncio.to_thread(self.put_writes, config, writes, task_id, task_path)

    async def adelete_thread(self, thread_id: str) -> None:
        await asyncio.to_thread(self.delete_thread, thread_id)


def state_conninfo(settings: Settings) -> str:
    """Connection string for the checkpointer role."""
    return psycopg.conninfo.make_conninfo(
        host=settings.postgres_host,
        port=settings.postgres_port,
        dbname=settings.postgres_db,
        user=STATE_ROLE,
        password=settings.agent_state_password.get_secret_value(),
        connect_timeout=5,
        application_name="ops-sql-agent-checkpointer",
    )


@contextmanager
def postgres_checkpointer(settings: Settings, max_size: int = 4) -> Iterator[ThreadedPostgresSaver]:
    """Open a pooled checkpointer, create/migrate its tables, close the pool on exit."""
    pool = ConnectionPool(
        state_conninfo(settings),
        min_size=1,
        max_size=max_size,
        # Settings required by PostgresSaver (same as its from_conn_string).
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        open=False,
    )
    pool.open(wait=True, timeout=10)
    try:
        saver = ThreadedPostgresSaver(pool)
        saver.setup()
        yield saver
    finally:
        pool.close()
