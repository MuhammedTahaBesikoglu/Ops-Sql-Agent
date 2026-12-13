"""Application settings loaded from environment variables / `.env`."""

from datetime import date
from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# src/ops_sql_agent/config.py -> project root. Lets MCP clients such as Claude Desktop start
# the server from any working directory and still find `.env` and `semantic/schema.yaml`.
PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """All runtime configuration. Field names map 1:1 to upper-case env vars."""

    model_config = SettingsConfigDict(
        env_file=(PROJECT_ROOT / ".env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # LLM
    llm_model: str = "anthropic:CHANGE_ME"
    anthropic_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    ollama_base_url: str = "http://127.0.0.1:11434"
    # Ollama's default context window is small; longer prompts are silently truncated.
    ollama_num_ctx: int = Field(default=8192, ge=2048)

    # Database
    # "127.0.0.1", not "localhost": on Windows localhost tries IPv6 first (+2 s per connect)
    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5432
    postgres_db: str = "ops"
    postgres_admin_user: str = "postgres"
    postgres_admin_password: SecretStr = SecretStr("")
    agent_reader_password: SecretStr = SecretStr("")
    agent_writer_password: SecretStr = SecretStr("")
    # LangGraph checkpointer role: owns only the agent_state schema (db/init/04_agent_state.sql)
    agent_state_password: SecretStr = SecretStr("")

    # MCP
    mcp_server_url: str = "http://127.0.0.1:8001/mcp"
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 8001
    # Comma-separated Host header patterns accepted by the streamable HTTP transport
    # (DNS-rebinding protection), e.g. "localhost:*,127.0.0.1:*,mcp:*".
    mcp_allowed_hosts: str = "localhost:*,127.0.0.1:*,[::1]:*"
    semantic_schema_path: Path = PROJECT_ROOT / "semantic" / "schema.yaml"

    # Agent
    reference_date: date | None = None
    max_sql_attempts: int = Field(default=3, ge=1)
    max_rows: int = Field(default=200, ge=1, le=1000)
    # Upper bound on records one approved action may create; larger plans are refused.
    max_escalations: int = Field(default=200, ge=1, le=1000)

    # Few-shot retrieval: verified question -> SQL pairs (semantic/examples.yaml), embedded into
    # knowledge.sql_examples (pgvector) by scripts/index_examples.py, searched by the MCP server.
    # Same "provider:model" format as LLM_MODEL. Changing it needs a re-index.
    embedding_model: str = "ollama:bge-m3"
    few_shot_examples_path: Path = PROJECT_ROOT / "semantic" / "examples.yaml"
    # Examples shown per question; 0 turns few-shot off (the MCP tool is not called).
    few_shot_k: int = Field(default=3, ge=0, le=10)
    # Cosine similarity below which an example is not shown (tuned for bge-m3: paraphrases of an
    # example scored >= 0.72, unrelated security/ambiguous questions <= 0.61).
    few_shot_min_similarity: float = Field(default=0.65, ge=-1.0, le=1.0)

    # Langfuse
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_host: str | None = None
    # The name the Langfuse v5 docs use; read too, so either variable works (see langfuse_url).
    langfuse_base_url: str | None = None

    @field_validator(
        "anthropic_api_key",
        "openai_api_key",
        "reference_date",
        "langfuse_public_key",
        "langfuse_secret_key",
        "langfuse_host",
        "langfuse_base_url",
        mode="before",
    )
    @classmethod
    def _empty_str_to_none(cls, value: object) -> object:
        """Treat empty env values (e.g. `REFERENCE_DATE=`) as unset."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @property
    def mcp_allowed_host_list(self) -> list[str]:
        """`mcp_allowed_hosts` split into a list."""
        return [h.strip() for h in self.mcp_allowed_hosts.split(",") if h.strip()]

    @property
    def langfuse_enabled(self) -> bool:
        """Tracing is enabled only when both Langfuse keys are present."""
        return bool(self.langfuse_public_key and self.langfuse_secret_key)

    @property
    def langfuse_url(self) -> str | None:
        """LANGFUSE_HOST, else LANGFUSE_BASE_URL; None = the SDK default (EU cloud)."""
        return self.langfuse_host or self.langfuse_base_url


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
