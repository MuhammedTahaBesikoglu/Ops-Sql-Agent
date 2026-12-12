"""Smoke-test the MCP server over a real transport by calling every tool.

    # stdio: starts the server as a subprocess
    uv run python scripts/mcp_smoke.py --stdio
    # streamable HTTP: server must already be running
    uv run python -m ops_sql_agent.mcp_server --transport streamable-http
    uv run python scripts/mcp_smoke.py --url http://localhost:8001/mcp

`create_escalation` is called with a non-existent order id (so nothing is written) unless
`--write ORDER_ID` is given.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Any

from mcp import Client, StdioServerParameters

from ops_sql_agent.config import PROJECT_ROOT


def _summary(result: Any) -> str:
    if result.is_error:
        return "ERROR -> " + result.content[0].text[:160]
    return "ok    -> " + json.dumps(result.structured_content, ensure_ascii=False)[:160]


async def run(target: str | StdioServerParameters, write_order_id: str | None) -> bool:
    """Call each tool once; return True if every expected outcome happened."""
    ok = True
    async with Client(target) as client:
        tools = [t.name for t in (await client.list_tools()).tools]
        print("tools:", tools)
        calls: list[tuple[str, dict[str, Any], bool]] = [
            ("list_tables", {}, False),
            ("describe_table", {"table": "olist.orders"}, False),
            ("get_business_definitions", {}, False),
            ("run_select", {"sql": "SELECT count(*) AS orders FROM olist.orders"}, False),
            ("run_select", {"sql": "DROP TABLE olist.orders"}, True),
            (
                "create_escalation",
                {
                    "order_id": write_order_id or "smoke-test-nonexistent-order",
                    "reason": "MCP smoke test",
                    "priority": "low",
                    "approved_by": "mcp-smoke",
                },
                write_order_id is None,
            ),
        ]
        for name, args, expect_error in calls:
            result = await client.call_tool(name, args)
            passed = result.is_error == expect_error
            ok &= passed
            print(f"[{'PASS' if passed else 'FAIL'}] {name:<26} {_summary(result)}")
        resource = await client.read_resource("semantic://schema")
        print(f"[PASS] resource semantic://schema   {len(resource.contents[0].text)} chars")
    return ok


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--stdio", action="store_true", help="spawn the server over stdio")
    group.add_argument("--url", help="streamable HTTP endpoint, e.g. http://localhost:8001/mcp")
    parser.add_argument("--write", metavar="ORDER_ID", help="really create an escalation")
    args = parser.parse_args()

    target: str | StdioServerParameters
    if args.stdio:
        target = StdioServerParameters(
            command=sys.executable,
            args=["-m", "ops_sql_agent.mcp_server", "--transport", "stdio"],
            cwd=str(PROJECT_ROOT),
        )
    else:
        target = args.url
    return 0 if asyncio.run(run(target, args.write)) else 1


if __name__ == "__main__":
    sys.exit(main())
