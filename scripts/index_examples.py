"""Embed `semantic/examples.yaml` into `knowledge.sql_examples` (few-shot bank, pgvector).

    uv run python scripts/index_examples.py                 # EMBEDDING_MODEL from .env
    uv run python scripts/index_examples.py --best-effort   # Docker: warn and exit 0 on failure

Connects as the admin (the only role that may write the bank). Idempotent: the rows of the
configured embedding model are replaced in one transaction. Every SQL must pass the agent's
validator; `tests/test_examples_bank.py` also runs each one as agent_reader.
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

import psycopg

from ops_sql_agent.config import get_settings
from ops_sql_agent.knowledge import build_embedder, index_examples, load_examples

log = logging.getLogger("index_examples")


def admin_conninfo() -> str:
    s = get_settings()
    return psycopg.conninfo.make_conninfo(
        host=s.postgres_host,
        port=s.postgres_port,
        dbname=s.postgres_db,
        user=s.postgres_admin_user,
        password=s.postgres_admin_password.get_secret_value(),
        connect_timeout=10,
    )


def run(path: Path) -> int:
    settings = get_settings()
    examples = load_examples(path)
    if not examples:
        raise SystemExit(f"no examples in {path}")
    started = time.perf_counter()
    with psycopg.connect(admin_conninfo()) as conn:
        count = index_examples(conn, examples, build_embedder(settings), settings.embedding_model)
    log.info(
        "%d examples indexed with %s in %.1fs",
        count,
        settings.embedding_model,
        time.perf_counter() - started,
    )
    return count


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--file", type=Path, default=None, help="default: FEW_SHOT_EXAMPLES_PATH")
    parser.add_argument(
        "--best-effort",
        action="store_true",
        help="log a warning and exit 0 if indexing fails (few-shot is then just empty)",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        run(args.file or get_settings().few_shot_examples_path)
    except Exception:
        if not args.best_effort:
            raise
        log.warning("indexing failed; the agent runs without few-shot examples", exc_info=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
