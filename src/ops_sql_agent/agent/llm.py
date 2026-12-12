"""LLM setup and the LangChain implementation of the `AgentLLM` protocol.

The model comes from `LLM_MODEL` (e.g. `ollama:qwen2:latest`, `anthropic:<model>`), loaded with
`init_chat_model`; no model name is hard-coded.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from typing import Any

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel

from ops_sql_agent.agent import prompts
from ops_sql_agent.agent.context import ActionDraft, RouteDecision, SQLDraft, TableSelection
from ops_sql_agent.config import Settings

log = logging.getLogger(__name__)


def build_chat_model(settings: Settings) -> BaseChatModel:
    """Instantiate the configured chat model with deterministic settings."""
    kwargs: dict[str, Any] = {"temperature": 0}
    if settings.llm_model.startswith("ollama:"):
        kwargs["base_url"] = settings.ollama_base_url
        # Ollama's default context window is small; prompts that exceed it are silently
        # truncated, which produces nonsense. Set it explicitly.
        kwargs["num_ctx"] = settings.ollama_num_ctx
    return init_chat_model(settings.llm_model, **kwargs)


class LangChainAgentLLM:
    """`AgentLLM` backed by a LangChain chat model with structured outputs."""

    def __init__(self, model: BaseChatModel) -> None:
        self._model = model
        self._route = model.with_structured_output(RouteDecision)
        self._tables = model.with_structured_output(TableSelection)
        self._sql = model.with_structured_output(SQLDraft)
        self._action = model.with_structured_output(ActionDraft)

    async def route(self, question: str, reference_date: dt.date | None = None) -> RouteDecision:
        system = prompts.ROUTE_SYSTEM.format(reference_date=_ref(reference_date))
        return await self._route.ainvoke([("system", system), ("human", question)])

    async def select_tables(self, question: str, tables: list[dict[str, Any]]) -> list[str]:
        system = prompts.SELECT_TABLES_SYSTEM.format(reference_date="-")
        human = f"Tablolar:\n{prompts.build_table_list(tables)}\n\nSoru: {question}"
        selection = await self._tables.ainvoke([("system", system), ("human", human)])
        return selection.tables

    async def generate_sql(
        self, question: str, schema_context: str, reference_date: dt.date
    ) -> SQLDraft:
        system = _sql_system(schema_context, reference_date)
        return await self._sql.ainvoke([("system", system), ("human", question)])

    async def fix_sql(
        self,
        question: str,
        schema_context: str,
        reference_date: dt.date,
        previous_sql: str,
        error: str,
    ) -> SQLDraft:
        system = _sql_system(schema_context, reference_date)
        human = prompts.FIX_SQL_HUMAN.format(
            question=question, previous_sql=previous_sql, error=error
        )
        return await self._sql.ainvoke([("system", system), ("human", human)])

    async def answer(self, question: str, result: dict[str, Any]) -> str:
        human = prompts.ANSWER_HUMAN.format(
            question=question,
            shown=len(result["rows"]),
            row_count=result["row_count"],
            truncated=result["truncated"],
            result_json=json.dumps(
                {"columns": result["columns"], "rows": result["rows"]}, ensure_ascii=False
            ),
        )
        system = prompts.ANSWER_SYSTEM.format(reference_date="-")
        message = await self._model.ainvoke([("system", system), ("human", human)])
        return _text(message.content)

    async def draft_action(self, question: str, record_count: int) -> ActionDraft:
        system = prompts.ACTION_SYSTEM.format(reference_date="-")
        human = prompts.ACTION_HUMAN.format(question=question, record_count=record_count)
        return await self._action.ainvoke([("system", system), ("human", human)])


def _sql_system(schema_context: str, reference_date: dt.date | None) -> str:
    return prompts.SQL_SYSTEM.format(
        reference_date=_ref(reference_date),
        date_hints=prompts.date_hints(reference_date),
        schema_context=schema_context,
    )


def _ref(value: dt.date | None) -> str:
    return prompts.format_reference_date(value) if value else "-"


def _text(content: Any) -> str:
    """Message content can be a string or a list of content blocks."""
    if isinstance(content, str):
        return content.strip()
    return "".join(
        block.get("text", "") if isinstance(block, dict) else str(block) for block in content
    ).strip()
