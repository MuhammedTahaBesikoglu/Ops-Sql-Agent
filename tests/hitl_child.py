"""Child process for the restart test: ask a write question, stop at the approval, exit.

    python -m tests.hitl_child <thread_id>

Uses the real Postgres checkpointer and the real MCP server (in-process) with a scripted LLM.
Prints the approval request as JSON on stdout.
"""

from __future__ import annotations

import asyncio
import json
import sys

from ops_sql_agent.agent.checkpoint import postgres_checkpointer
from ops_sql_agent.agent.mcp_client import MCPDatabase
from ops_sql_agent.agent.runtime import Agent, resolve_reference_date
from ops_sql_agent.config import get_settings
from ops_sql_agent.mcp_server.server import build_server
from tests.agent_fakes import FakeLLM

QUESTION = "Ağustos 2018'de 7 günden fazla geciken siparişler için eskalasyon kaydı aç."


TARGET_COUNT = 3
# A deterministic, small set of real order ids.
TARGETS_SQL = "SELECT DISTINCT o.order_id FROM olist.orders AS o ORDER BY o.order_id LIMIT 3"


def scripted_llm() -> FakeLLM:
    return FakeLLM(intent="write", tables=["olist.orders"], sqls=[TARGETS_SQL])


async def main(thread_id: str) -> None:
    settings = get_settings()
    with postgres_checkpointer(settings) as checkpointer:
        async with MCPDatabase.connect(build_server(settings)) as db:
            ref = await resolve_reference_date(db, settings)
            agent = Agent(scripted_llm(), db, ref, settings, checkpointer=checkpointer)
            run = await agent.ask(QUESTION, thread_id=thread_id)
    print(json.dumps(run.approval_request))  # ASCII-escaped: safe on any console code page


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
