"""End-to-end without a real LLM: scripted model + real MCP server + real database."""

import pytest

from ops_sql_agent.agent.mcp_client import MCPDatabase
from ops_sql_agent.agent.runtime import Agent, resolve_reference_date
from ops_sql_agent.config import get_settings
from ops_sql_agent.mcp_server.server import build_server
from tests.agent_fakes import FakeLLM

pytestmark = pytest.mark.integration


async def test_scripted_llm_through_real_mcp_and_db(connect) -> None:
    bad = "SELECT customer_state, count(*) AS n FROM olist.orders GROUP BY 1"
    fixed = (
        "SELECT c.customer_state, count(*) AS n FROM olist.orders o "
        "JOIN olist.customers c ON c.customer_id = o.customer_id "
        "GROUP BY 1 ORDER BY n DESC LIMIT 1"
    )
    # the full Olist data gives [["SP", 41746]]; CI's synthetic fixture gives other counts
    expected = [list(row) for row in connect("admin").execute(fixed).fetchall()]
    llm = FakeLLM(tables=["orders", "customers"], sqls=[bad, fixed], answer_text="En çok SP.")
    settings = get_settings()
    async with MCPDatabase.connect(build_server(settings)) as db:
        ref = await resolve_reference_date(db, settings)
        agent = Agent(llm=llm, db=db, reference_date=ref, settings=settings)
        run = await agent.ask("En çok sipariş veren eyalet hangisi?")

    state = run.state
    assert ref.isoformat() == "2018-10-17"
    assert state["attempts"] == 2
    # the real server's error message (with real column list) reached the fixer
    _, fix_args = next(c for c in llm.calls if c[0] == "fix_sql")
    assert 'column "customer_state" does not exist' in fix_args["error"]
    assert "Columns of olist.orders:" in fix_args["error"]
    assert state["result"]["rows"] == expected
    assert state["result"]["sql"].endswith("LIMIT 1")
    # real describe_table output (from the semantic layer) fed the prompts
    assert "customer_unique_id" in state["schema_context"]
