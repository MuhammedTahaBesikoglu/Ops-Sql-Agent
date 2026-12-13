"""The agent's only path to the database: an MCP client session (official SDK v2 `Client`).

`langchain-mcp-adapters` is not used: its current releases require `mcp<2`, and the explicit
graph calls tools from its own nodes, so it does not need LangChain tool objects.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from mcp import Client, StdioServerParameters
from mcp.server import MCPServer

from ops_sql_agent.agent.context import ToolCallError
from ops_sql_agent.config import PROJECT_ROOT
from ops_sql_agent.observability import Tracing, tool_output

MCPTarget = str | StdioServerParameters | MCPServer
"""A streamable HTTP URL, a stdio command, or (in tests) an in-process server."""


def stdio_target(python: str) -> StdioServerParameters:
    """Spawn the project's MCP server over stdio with the given Python interpreter."""
    return StdioServerParameters(
        command=python,
        args=["-m", "ops_sql_agent.mcp_server", "--transport", "stdio"],
        cwd=str(PROJECT_ROOT),
    )


class MCPDatabase:
    """`DatabasePort` implementation over an open MCP client session."""

    def __init__(self, client: Client, tracing: Tracing | None = None) -> None:
        self._client = client
        self._tracing = tracing or Tracing.disabled()

    @classmethod
    @asynccontextmanager
    async def connect(
        cls, target: MCPTarget, timeout_seconds: float = 30.0, tracing: Tracing | None = None
    ) -> AsyncIterator[MCPDatabase]:
        """Open one session for the lifetime of the context (reused across graph runs)."""
        async with Client(target, read_timeout_seconds=timeout_seconds) as client:
            yield cls(client, tracing)

    async def call(self, tool: str, **arguments: Any) -> dict[str, Any]:
        """Call a tool and return its structured result, or raise ToolCallError.

        Each call is a `mcp.<tool>` span in the current trace (when tracing is enabled).
        """
        with self._tracing.tool(tool, arguments) as span:
            try:
                result = await self._call(tool, arguments)
            except ToolCallError as exc:
                span.update(
                    level="ERROR", status_message=exc.message, output={"error": exc.message}
                )
                raise
            span.update(output=tool_output(result))
            return result

    async def _call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = await self._client.call_tool(tool, arguments)
        if result.is_error:
            text = " ".join(getattr(c, "text", "") for c in result.content).strip()
            raise ToolCallError(tool, _strip_sdk_prefix(text, tool) or f"{tool} failed")
        if result.structured_content is None:
            raise ToolCallError(tool, f"{tool} returned no structured content")
        return result.structured_content

    async def list_tables(self) -> list[dict[str, Any]]:
        return (await self.call("list_tables"))["tables"]

    async def describe_table(self, table: str) -> dict[str, Any]:
        return await self.call("describe_table", table=table)

    async def business_definitions(self) -> dict[str, Any]:
        return await self.call("get_business_definitions")

    async def run_select(self, sql: str, max_rows: int) -> dict[str, Any]:
        return await self.call("run_select", sql=sql, max_rows=max_rows)

    async def similar_queries(self, question: str, k: int) -> list[dict[str, Any]]:
        return (await self.call("find_similar_queries", question=question, k=k))["examples"]

    async def create_escalation(
        self, order_id: str, reason: str, priority: str, approved_by: str
    ) -> dict[str, Any]:
        return await self.call(
            "create_escalation",
            order_id=order_id,
            reason=reason,
            priority=priority,
            approved_by=approved_by,
        )


def _strip_sdk_prefix(text: str, tool: str) -> str:
    """Drop the SDK's 'Error executing tool <name>: ' prefix; the LLM only needs the cause."""
    prefix = f"Error executing tool {tool}: "
    return text[len(prefix) :] if text.startswith(prefix) else text
