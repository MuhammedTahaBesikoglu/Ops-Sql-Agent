"""Command-line interface.

    uv run python -m ops_sql_agent.cli "Tahmini teslim tarihini aşan siparişlerin oranı nedir?"
    uv run python -m ops_sql_agent.cli --url http://127.0.0.1:8001/mcp "..."   # running server

Write requests stop for approval. In a terminal you are asked right away (e/h, Enter = decide
later). A pending approval is stored in Postgres (checkpointer), so it can be answered later,
from another process:

    uv run python -m ops_sql_agent.cli --pending <thread_id>
    uv run python -m ops_sql_agent.cli --resume <thread_id> --approve [--approver ayse]
    uv run python -m ops_sql_agent.cli --resume <thread_id> --reject --note "yanlış dönem"

By default the MCP server is started as a stdio subprocess, so only the Docker DB (and the
LLM) need to be running.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import logging
import sys
from typing import Any

from pydantic import ValidationError

from ops_sql_agent.agent.checkpoint import postgres_checkpointer
from ops_sql_agent.agent.llm import LangChainAgentLLM, build_chat_model
from ops_sql_agent.agent.mcp_client import MCPDatabase, MCPTarget, stdio_target
from ops_sql_agent.agent.runtime import Agent, AgentRun, resolve_reference_date
from ops_sql_agent.config import get_settings
from ops_sql_agent.observability import Tracing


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
    if run.answer:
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


def print_approval_request(request: dict[str, Any], thread_id: str) -> None:
    print(f"\n🛑 ONAY GEREKİYOR (thread: {thread_id})\n{request['message']}\n")


def ask_decision(approver: str) -> dict[str, Any] | None:
    """Interactive yes/no. None = decide later (the request stays pending)."""
    try:
        answer = input("Onaylıyor musun? [e = evet, h = hayır, Enter = sonra karar ver]: ")
    except EOFError:
        return None
    answer = answer.strip().casefold()
    if answer in ("e", "evet"):
        return {"approved": True, "approved_by": approver}
    if answer in ("h", "hayır", "hayir"):
        note = input("Red sebebi (opsiyonel): ").strip() or None
        return {"approved": False, "approved_by": approver, "note": note}
    return None


async def main_async(args: argparse.Namespace, target: MCPTarget) -> int:
    settings = get_settings()
    llm = LangChainAgentLLM(build_chat_model(settings))
    tracing = Tracing.from_settings(settings)
    try:
        with postgres_checkpointer(settings) as checkpointer:
            async with MCPDatabase.connect(target, tracing=tracing) as db:
                reference_date = await resolve_reference_date(db, settings)
                agent = Agent(
                    llm=llm,
                    db=db,
                    reference_date=reference_date,
                    settings=settings,
                    checkpointer=checkpointer,
                    tracing=tracing,
                    trace_tags=["cli"],
                )
                return await _dispatch(agent, args)
    finally:
        tracing.shutdown()  # a short-lived process must flush before it exits


async def _dispatch(agent: Agent, args: argparse.Namespace) -> int:
    if args.pending:
        request = await agent.pending(args.pending)
        if request is None:
            print(f"Thread {args.pending} için bekleyen onay yok.")
            return 1
        print_approval_request(request, args.pending)
        return 0

    if args.resume:
        if not (args.approve or args.reject):
            print("--resume ile birlikte --approve veya --reject ver.", file=sys.stderr)
            return 2
        decision = {"approved": bool(args.approve), "approved_by": args.approver}
        if args.note:
            decision["note"] = args.note
        return await _resume(agent, args.resume, decision, args.rows)

    run = await agent.ask(args.question, thread_id=args.thread)
    print_run(run, args.rows)
    if not run.awaiting_approval:
        return 0
    print_approval_request(run.approval_request or {}, run.thread_id)
    decision = None if args.no_prompt or not sys.stdin.isatty() else ask_decision(args.approver)
    if decision is None:
        print(
            "Onay bekliyor; hiçbir kayıt yazılmadı. Daha sonra:\n"
            f"  uv run python -m ops_sql_agent.cli --resume {run.thread_id} --approve\n"
            f"  uv run python -m ops_sql_agent.cli --resume {run.thread_id} --reject"
        )
        return 0
    return await _resume(agent, run.thread_id, decision, args.rows)


async def _resume(agent: Agent, thread_id: str, decision: dict[str, Any], rows: int) -> int:
    try:
        run = await agent.resume(thread_id, decision)
    except LookupError:
        print(f"Thread {thread_id} için bekleyen onay yok.", file=sys.stderr)
        return 1
    except ValidationError as exc:
        print(f"Geçersiz onay bilgisi, istek beklemede kaldı: {exc}", file=sys.stderr)
        return 2
    print(f"\n✅ {run.answer}" if run.state.get("write_result") else f"\n{run.answer}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ops-sql-agent: Türkçe soru -> SQL -> cevap")
    parser.add_argument("question", nargs="?", help="Türkçe soru")
    parser.add_argument("--url", help="çalışan MCP server (streamable HTTP), ör. MCP_SERVER_URL")
    parser.add_argument("--rows", type=int, default=15, help="gösterilecek satır sayısı")
    parser.add_argument("--thread", help="konuşma/thread id (varsayılan: yeni)")
    parser.add_argument("--no-prompt", action="store_true", help="onayı sorma, beklemede bırak")
    parser.add_argument("--pending", metavar="THREAD", help="bekleyen onay isteğini göster")
    parser.add_argument("--resume", metavar="THREAD", help="bekleyen onayı cevapla")
    decision = parser.add_mutually_exclusive_group()
    decision.add_argument("--approve", action="store_true", help="--resume ile: onayla")
    decision.add_argument("--reject", action="store_true", help="--resume ile: reddet")
    parser.add_argument("--note", help="karar notu (ör. red sebebi)")
    parser.add_argument(
        "--approver", default=getpass.getuser(), help="onaylayan kişi (varsayılan: OS kullanıcısı)"
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    if not (args.question or args.pending or args.resume):
        parser.error("bir soru, --pending veya --resume gerekli")
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, stream=sys.stderr)
    # Windows consoles default to a legacy code page; make Turkish output and emoji safe.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    target: MCPTarget = args.url or stdio_target(sys.executable)
    return asyncio.run(main_async(args, target))


if __name__ == "__main__":
    sys.exit(main())
