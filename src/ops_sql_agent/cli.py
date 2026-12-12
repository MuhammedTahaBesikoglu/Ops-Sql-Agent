"""Command-line interface.

    uv run python -m ops_sql_agent.cli "Tahmini teslim tarihini aşan siparişlerin oranı nedir?"
    uv run python -m ops_sql_agent.cli --url http://localhost:8001/mcp "..."   # running server

By default the MCP server is started as a stdio subprocess, so only the Docker DB (and the
LLM) need to be running.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from typing import Any

from ops_sql_agent.agent.llm import LangChainAgentLLM, build_chat_model
from ops_sql_agent.agent.mcp_client import MCPDatabase, MCPTarget, stdio_target
from ops_sql_agent.agent.runtime import Agent, AgentRun, resolve_reference_date
from ops_sql_agent.config import get_settings


def format_table(columns: list[str], rows: list[list[Any]], limit: int) -> str:
    """Plain-text table of the first `limit` rows."""
    shown = [["" if v is None else str(v) for v in row] for row in rows[:limit]]
    widths = [
        min(40, max(len(c), *(len(r[i]) for r in shown))) if shown else len(c)
        for i, c in enumerate(columns)
    ]

    def line(cells: list[str]) -> str:
        return " | ".join(cell[:w].ljust(w) for cell, w in zip(cells, widths, strict=True))

    out = [line(columns), "-+-".join("-" * w for w in widths), *(line(r) for r in shown)]
    if len(rows) > limit:
        out.append(f"... ({len(rows) - limit} satır daha)")
    return "\n".join(out)


def print_run(run: AgentRun, show_rows: int) -> None:
    """Human-readable output (Turkish labels)."""
    state = run.state
    print(f"\n💬 Cevap:\n{run.answer}\n")
    result = state.get("result")
    if state.get("sql"):
        print(f"🧾 Çalıştırılan SQL:\n{(result or {}).get('sql') or state['sql']}\n")
    if result:
        truncated = ", kısaltıldı" if result["truncated"] else ""
        print(f"📊 Sonuç ({result['row_count']} satır{truncated}):")
        print(format_table(result["columns"], result["rows"], show_rows))
        print()
    grounded = state.get("answer_grounded")
    print(
        f"ℹ️  intent={state.get('intent')} | deneme={state.get('attempts', 0)} | "
        f"tablolar={', '.join(state.get('relevant_tables') or []) or '-'} | "
        f"cevap_doğrulandı={'-' if grounded is None else grounded} | süre={run.seconds:.1f} sn"
    )
    if state.get("sql_error"):
        print(f"⚠️  Son hata: {state['sql_error']}")


async def main_async(question: str, target: MCPTarget, show_rows: int) -> int:
    settings = get_settings()
    llm = LangChainAgentLLM(build_chat_model(settings))
    async with MCPDatabase.connect(target) as db:
        reference_date = await resolve_reference_date(db, settings)
        agent = Agent(llm=llm, db=db, reference_date=reference_date, settings=settings)
        run = await agent.ask(question)
    print_run(run, show_rows)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ops-sql-agent: Türkçe soru -> SQL -> cevap")
    parser.add_argument("question", help="Türkçe soru")
    parser.add_argument("--url", help="çalışan MCP server (streamable HTTP), ör. MCP_SERVER_URL")
    parser.add_argument("--rows", type=int, default=15, help="gösterilecek satır sayısı")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, stream=sys.stderr)
    # Windows consoles default to a legacy code page; make Turkish output and emoji safe.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    target: MCPTarget = args.url or stdio_target(sys.executable)
    return asyncio.run(main_async(args.question, target, args.rows))


if __name__ == "__main__":
    sys.exit(main())
