# CLAUDE.md — ops-sql-agent

Full spec: `../ops-sql-agent-spec.md`. Implement phases (spec §14) in order; stop and summarize after each.

## Rules
1. **Check current docs before using a library.** MCP Python SDK v2, LangGraph 1.x, LangChain 1.x, Langfuse v5 changed APIs; don't write old APIs from memory.
2. **No guessing.** Read dataset column names, model names and library functions from the real source. Ask when unsure.
3. **Tests first** for `sql_validator.py`.
4. **Never commit secrets or data:** `.env`, API keys, `data/raw/` stay out of git.
5. Small Conventional Commits (`feat:`, `fix:`, `test:`, `chore:` ...).
6. **Code in English, user-facing text in Turkish.**
7. Type hints + docstrings; short, testable functions.

## Commands
- Install: `uv sync`
- DB: `docker compose up -d db`
- Full stack: `docker compose up --build` (db, loader, mcp, api, ui; ports on 127.0.0.1)
- API locally: `uv run uvicorn ops_sql_agent.api.main:app` (needs MCP over HTTP: `uv run python -m ops_sql_agent.mcp_server --transport streamable-http`)
- UI locally: `uv run streamlit run ui/app.py`
- Load data: `uv run python scripts/load_olist.py` (idempotent; re-run after `docker compose down -v`)
- Few-shot bank: edit `semantic/examples.yaml`, then `uv run python scripts/index_examples.py` (needs `ollama pull bge-m3`). Never copy an eval question or a gold SQL with only constants changed (`tests/test_examples_bank.py` checks).
- Tests: `uv run pytest` (`-m "not integration"` to skip DB tests)
- Eval: `uv run python -m evals.run --config semantic --config no-semantic` (~1.5 h on local qwen2; don't run DB-writing tests meanwhile: security cases compare a DB fingerprint)
- CI fixture: `uv run python scripts/make_ci_fixture.py` (synthetic Olist-shaped CSVs; CI fails if it is stale). Tests must not hard-code full-dataset numbers: read expected values from the DB.
- Demo GIF: `uv run --script scripts/record_demo.py` (needs the full stack + Ollama; then delete `approved_by = 'demo'` escalations)
- Lint/format: `uv run ruff check .` / `uv run ruff format .`
- Hooks: `uv run pre-commit install`

## Tracing
`observability.py`: `Tracing.from_settings()` (disabled + warning without LANGFUSE_* keys). One ask/resume = one trace (session = thread_id); MCP tool spans only inside a run. Tests use an in-memory OTel `span_exporter` (no server).

## Security model (do not weaken)
DB roles are the last line of defense: `agent_reader` = SELECT only; `agent_writer` = INSERT on `ops.escalations` only (+ SELECT(id)); `agent_state` = only its own `agent_state` schema (checkpoints); `knowledge` (few-shot bank) = written by admin only, read by `agent_reader` through `find_similar_queries`, not allowlisted for `run_select`; `statement_timeout = 5s`. Writes need human approval (`interrupt`). sqlglot validation and prompts are extra layers, never the only one.
