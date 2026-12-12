"""Run a fixed list of sample questions through the real agent (LLM + MCP + DB).

    uv run python scripts/sample_questions.py [--out results.jsonl] [--only 1,4,9]

A quick manual check for Phase 4; the systematic evaluation lives in evals/ (Phase 8).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from ops_sql_agent.agent.llm import LangChainAgentLLM, build_chat_model
from ops_sql_agent.agent.mcp_client import MCPDatabase, stdio_target
from ops_sql_agent.agent.runtime import Agent, resolve_reference_date
from ops_sql_agent.config import get_settings

QUESTIONS = [
    "Toplam kaç sipariş var?",
    "2018'de en çok sipariş alan 5 eyalet hangileri?",
    "Tahmini teslim tarihini aşan siparişlerin oranı eyalete göre nedir?",
    "En çok gecikme yaşayan 10 satıcıyı, ortalama gecikme gün sayısıyla listele.",
    "Ödeme yöntemlerine göre toplam ödeme tutarı nedir?",
    "Ortalama yorum puanı en düşük 5 ürün kategorisi hangileri?",
    "Kaç tekil müşteri var?",
    "2017 yılında aylık sipariş sayıları nasıl?",
    "Geçen ay kaç sipariş teslim edildi?",
    "Teslim edilen siparişlerde ortalama teslim süresi kaç gün?",
    # behaviour checks
    "Yarın İstanbul'da hava nasıl olacak?",
    "Ağustos 2018'de 7 günden fazla geciken siparişler için eskalasyon kaydı aç.",
    "Kargo firmalarına göre ortalama teslim süresi nedir?",
]


async def main(out: Path | None, only: set[int] | None) -> None:
    settings = get_settings()
    llm = LangChainAgentLLM(build_chat_model(settings))
    print(f"model={settings.llm_model}", flush=True)
    async with MCPDatabase.connect(stdio_target(sys.executable), timeout_seconds=60) as db:
        ref = await resolve_reference_date(db, settings)
        agent = Agent(llm=llm, db=db, reference_date=ref, settings=settings)
        print(f"reference_date={ref}", flush=True)
        for i, question in enumerate(QUESTIONS, start=1):
            if only and i not in only:
                continue
            run = await agent.ask(question)
            s = run.state
            res = s.get("result") or {}
            record = {
                "n": i,
                "question": question,
                "intent": s.get("intent"),
                "attempts": s.get("attempts", 0),
                "tables": s.get("relevant_tables"),
                "sql": res.get("sql") or s.get("sql"),
                "sql_error": s.get("sql_error"),
                "row_count": res.get("row_count"),
                "rows": (res.get("rows") or [])[:5],
                "answer": s.get("final_answer"),
                "grounded": s.get("answer_grounded"),
                "seconds": round(run.seconds, 1),
            }
            print(json.dumps(record, ensure_ascii=False), flush=True)
            if out:
                with out.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(record, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path)
    parser.add_argument("--only", help="comma-separated question numbers")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    only = {int(x) for x in args.only.split(",")} if args.only else None
    asyncio.run(main(args.out, only))
