"""Shared fixtures for database testing."""

import os
from collections.abc import Generator

import pytest
from alembic import command
from alembic.config import Config
from dotenv import dotenv_values
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

_env_vars = dotenv_values(".env")
TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL") or _env_vars.get("TEST_DATABASE_URL")


@pytest.fixture(scope="session")
def test_db_url() -> str:
    """Return the test database URL, failing if not configured."""
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL not configured in environment or .env")
    return TEST_DATABASE_URL


@pytest.fixture(scope="session")
def alembic_cfg(test_db_url: str) -> Config:
    """Return an Alembic config configured for the test database."""
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", test_db_url)
    return cfg


@pytest.fixture(scope="session")
def test_engine(test_db_url: str, alembic_cfg: Config) -> Generator[Engine, None, None]:
    """Provide a test engine with migrations applied and teardown on finish."""
    # Ensure migrations are at head for the test database
    command.upgrade(alembic_cfg, "head")

    engine = create_engine(test_db_url)
    yield engine
    engine.dispose()
