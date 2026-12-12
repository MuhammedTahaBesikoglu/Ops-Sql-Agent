"""Application settings loaded from environment variables / `.env`."""

from datetime import date
from functools import lru_cache

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All runtime configuration. Field names map 1:1 to upper-case env vars."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # LLM
    llm_model: str = "anthropic:CHANGE_ME"
    anthropic_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    ollama_base_url: str = "http://localhost:11434"

    # Database
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "ops"
    postgres_admin_user: str = "postgres"
    postgres_admin_password: SecretStr = SecretStr("")
    agent_reader_password: SecretStr = SecretStr("")
    agent_writer_password: SecretStr = SecretStr("")

    # MCP
    mcp_server_url: str = "http://localhost:8001/mcp"

    # Agent
    reference_date: date | None = None
    max_sql_attempts: int = Field(default=3, ge=1)
    max_rows: int = Field(default=200, ge=1, le=1000)

    # Langfuse
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_host: str | None = None

    @field_validator(
        "anthropic_api_key",
        "openai_api_key",
        "reference_date",
        "langfuse_public_key",
        "langfuse_secret_key",
        "langfuse_host",
        mode="before",
    )
    @classmethod
    def _empty_str_to_none(cls, value: object) -> object:
        """Treat empty env values (e.g. `REFERENCE_DATE=`) as unset."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @property
    def langfuse_enabled(self) -> bool:
        """Tracing is enabled only when both Langfuse keys are present."""
        return bool(self.langfuse_public_key and self.langfuse_secret_key)


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
