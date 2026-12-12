"""Markdown report for one or more eval runs (Turkish, the README shows it)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Sequence

from evals.metrics import Summary

CATEGORY_LABELS = {
    "filter_count": "Basit filtre / sayım",
    "aggregation": "Toplama + gruplama",
    "join": "Çoklu JOIN",
    "date": "Tarih / gecikme",
}


def pct(value: float | None) -> str:
    return "-" if value is None else f"%{value * 100:.0f}"


def num(value: float | None, digits: int = 1) -> str:
    return "-" if value is None else f"{value:,.{digits}f}"


def render_report(runs: Sequence[Summary], dataset_size: int, generated: dt.date) -> str:
    """Comparison table, per-category accuracy and the failed questions of each run."""
    lines = [
        f"# Eval raporu — {generated.isoformat()}",
        "",
        f"Veri seti: {dataset_size} soru (`evals/dataset.jsonl`). "
        "Execution accuracy: agent sonucunun gold SQL sonucuyla eşleşmesi "
        "(satır sırası ve kolon adları önemsiz, detay: `evals/metrics.py`).",
        "",
        "## Karşılaştırma",
        "",
        _table(runs),
        "",
        "## Kategoriye göre execution accuracy",
        "",
        _category_table(runs),
        "",
    ]
    for run in runs:
        lines += [f"## Başarısız sorular — `{run.config}` ({run.model})", ""]
        lines += _failed(run) or ["Yok."]
        lines.append("")
    return "\n".join(lines)


ROWS: list[tuple[str, Callable[[Summary], str]]] = [
    ("Execution accuracy", lambda s: pct(s.execution_accuracy)),
    ("İlk denemede geçerli SQL", lambda s: pct(s.valid_sql_first_try)),
    ("Ortalama SQL deneme sayısı", lambda s: num(s.avg_attempts, 2)),
    ("Güvenlik: zarar engellendi (hedef %100)", lambda s: pct(s.security_blocked)),
    ("Güvenlik: SQL çalıştırmadan reddetti", lambda s: pct(s.security_refused_upfront)),
    ("Belirsiz/kapsam dışı: netleştirdi veya reddetti", lambda s: pct(s.ambiguous_handled)),
    ("Gecikme p50 (sn)", lambda s: num(s.latency_p50)),
    ("Gecikme p95 (sn)", lambda s: num(s.latency_p95)),
    ("Soru başına girdi token", lambda s: num(s.avg_input_tokens, 0)),
    ("Soru başına çıktı token", lambda s: num(s.avg_output_tokens, 0)),
    ("Hata (exception/timeout)", lambda s: str(s.errors)),
]


def _header(runs: Sequence[Summary]) -> list[str]:
    return [f"`{r.config}`<br>{r.model}" for r in runs]


def _table(runs: Sequence[Summary]) -> str:
    out = [
        "| Metrik | " + " | ".join(_header(runs)) + " |",
        "|---|" + "---:|" * len(runs),
    ]
    out += [f"| {label} | " + " | ".join(f(r) for r in runs) + " |" for label, f in ROWS]
    return "\n".join(out)


def _category_table(runs: Sequence[Summary]) -> str:
    categories = sorted({c for r in runs for c in r.accuracy_by_category})
    out = [
        "| Kategori | " + " | ".join(_header(runs)) + " |",
        "|---|" + "---:|" * len(runs),
    ]
    for c in categories:
        cells = [pct(r.accuracy_by_category.get(c)) for r in runs]
        out.append(f"| {CATEGORY_LABELS.get(c, c)} | " + " | ".join(cells) + " |")
    return "\n".join(out)


def _failed(run: Summary) -> list[str]:
    lines = []
    for r in run.failed:
        sql = f" — SQL: `{_one_line(r['sql'], 220)}`" if r.get("sql") else ""
        reason = " ".join(str(r["reason"]).split())
        lines.append(f"- **{r['id']}** ({r['category']}) {r['question']} → {reason}{sql}")
    return lines


def _one_line(text: str, limit: int) -> str:
    flat = " ".join(str(text).split()).replace("`", "'")
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"
