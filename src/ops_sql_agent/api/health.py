"""Health checks beyond MCP/DB: the checkpointer database and the LLM provider."""

from __future__ import annotations

import asyncio

import httpx

from ops_sql_agent.agent.checkpoint import ThreadedPostgresSaver
from ops_sql_agent.api.schemas import Check
from ops_sql_agent.config import Settings


async def check_checkpointer(saver: ThreadedPostgresSaver) -> Check:
    """Can the agent_state role reach its schema?"""

    def ping() -> None:
        with saver.conn.connection() as conn:  # type: ignore[union-attr] - a ConnectionPool
            conn.execute("SELECT 1")

    await asyncio.to_thread(ping)
    return Check(ok=True, detail="agent_state (checkpointer) bağlantısı")


async def check_llm(settings: Settings, timeout: float = 5.0) -> Check:
    """Ollama: server reachable and the model pulled. Paid APIs: only that a key is set
    (a health check must not spend money)."""
    provider, _, model = settings.llm_model.partition(":")
    if provider == "ollama":
        async with httpx.AsyncClient(base_url=settings.ollama_base_url, timeout=timeout) as client:
            response = await client.get("/api/tags")
            response.raise_for_status()
        names = {m.get("name") for m in response.json().get("models", [])}
        if model in names:
            return Check(ok=True, detail=f"ollama: {model}")
        return Check(ok=False, detail=f"ollama çalışıyor ama `{model}` modeli yok")
    keys = {"anthropic": settings.anthropic_api_key, "openai": settings.openai_api_key}
    if provider in keys:
        if keys[provider] is None:
            return Check(ok=False, detail=f"{provider} API anahtarı tanımlı değil")
        return Check(ok=True, detail=f"{settings.llm_model} (anahtar var; çağrı yapılmadı)")
    return Check(ok=True, detail=f"{settings.llm_model} (kontrol edilmedi)")
