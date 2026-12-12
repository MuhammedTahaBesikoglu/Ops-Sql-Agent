"""Smoke tests for settings loading."""

from datetime import date

import pytest

from ops_sql_agent.config import Settings


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """Isolate tests from the developer's real `.env` and environment."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    return monkeypatch


def test_defaults_load_without_env_file(clean_env: pytest.MonkeyPatch) -> None:
    settings = Settings(_env_file=None)
    assert settings.max_sql_attempts == 3
    assert settings.max_rows == 200
    assert settings.reference_date is None
    assert settings.langfuse_enabled is False


def test_empty_values_are_treated_as_unset(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("REFERENCE_DATE", "")
    clean_env.setenv("LANGFUSE_PUBLIC_KEY", "")
    settings = Settings(_env_file=None)
    assert settings.reference_date is None
    assert settings.langfuse_public_key is None


def test_reference_date_and_langfuse_parse(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("REFERENCE_DATE", "2018-10-17")
    clean_env.setenv("LANGFUSE_PUBLIC_KEY", "pk")
    clean_env.setenv("LANGFUSE_SECRET_KEY", "sk")
    settings = Settings(_env_file=None)
    assert settings.reference_date == date(2018, 10, 17)
    assert settings.langfuse_enabled is True


@pytest.mark.parametrize("name", ["LANGFUSE_HOST", "LANGFUSE_BASE_URL"])
def test_langfuse_host_accepts_both_env_names(clean_env: pytest.MonkeyPatch, name: str) -> None:
    clean_env.setenv(name, "https://us.cloud.langfuse.com")
    assert Settings(_env_file=None).langfuse_url == "https://us.cloud.langfuse.com"


def test_empty_langfuse_host_does_not_hide_base_url(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("LANGFUSE_HOST", "")  # e.g. copied from .env.example
    clean_env.setenv("LANGFUSE_BASE_URL", "https://us.cloud.langfuse.com")
    assert Settings(_env_file=None).langfuse_url == "https://us.cloud.langfuse.com"
