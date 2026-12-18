"""Tests for configuration loading and validation."""

import pytest

from jobagent.config import Settings, get_settings


def test_config_loads_with_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """Config loads successfully when DATABASE_URL is present."""
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql+psycopg://user:pass@localhost:5432/testdb"
    )
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")

    settings = get_settings()
    assert (
        settings.DATABASE_URL == "postgresql+psycopg://user:pass@localhost:5432/testdb"
    )
    assert settings.LOG_LEVEL == "DEBUG"


def test_config_missing_database_url_fails_clearly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Config loading fails with a clear message when DATABASE_URL is missing or empty."""
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(ValueError) as exc_info:
        Settings(DATABASE_URL="")

    assert (
        "Missing required configuration: DATABASE_URL must be set in environment or .env"
        in str(exc_info.value)
    )
