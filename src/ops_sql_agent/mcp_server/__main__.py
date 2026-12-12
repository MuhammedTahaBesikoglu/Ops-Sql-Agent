"""Run the MCP server.

uv run python -m ops_sql_agent.mcp_server --transport stdio
uv run python -m ops_sql_agent.mcp_server --transport streamable-http [--host H --port P]
"""

from __future__ import annotations

import argparse
import logging
import sys

from mcp.server.transport_security import TransportSecuritySettings

from ops_sql_agent.config import get_settings
from ops_sql_agent.mcp_server.server import build_server


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Logs go to stderr (stdout is the protocol channel for stdio)."""
    settings = get_settings()
    parser = argparse.ArgumentParser(description="ops-sql-agent MCP server")
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    parser.add_argument("--host", default=settings.mcp_host)
    parser.add_argument("--port", type=int, default=settings.mcp_port)
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(message)s"
    )
    server = build_server(settings)

    if args.transport == "stdio":
        server.run("stdio")
    else:
        hosts = settings.mcp_allowed_host_list
        server.run(
            "streamable-http",
            host=args.host,
            port=args.port,
            # Explicit DNS-rebinding protection: the SDK only enables it by itself for
            # loopback hosts, not for 0.0.0.0 inside Docker.
            transport_security=TransportSecuritySettings(
                enable_dns_rebinding_protection=True,
                allowed_hosts=hosts,
                allowed_origins=[f"http://{h}" for h in hosts],
            ),
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
