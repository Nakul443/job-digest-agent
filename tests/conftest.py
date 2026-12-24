"""Shared fixtures for database testing and offline network guard."""

import ipaddress
import os
import socket
from collections.abc import Generator
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from dotenv import dotenv_values
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

_env_vars = dotenv_values(".env")
TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL") or _env_vars.get("TEST_DATABASE_URL")


def pytest_configure(config: pytest.Config) -> None:
    """Register custom markers."""
    config.addinivalue_line(
        "markers",
        "allow_network: explicitly opt in to outbound network access for a test",
    )


def _is_loopback_host(host: Any) -> bool:
    if not isinstance(host, str):
        return False
    h = host.strip().lower()
    if h in ("localhost", "127.0.0.1", "::1", ""):
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def block_outbound_network(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Block all outbound network connections except loopback and Unix sockets."""
    if request.node.get_closest_marker("allow_network"):
        return

    orig_connect = socket.socket.connect
    orig_connect_ex = socket.socket.connect_ex

    def _guard_address(sock: socket.socket, address: Any) -> None:
        if sock.family == getattr(socket, "AF_UNIX", -1):
            return
        if isinstance(address, tuple) and len(address) >= 1:
            host = address[0]
            if _is_loopback_host(host):
                return
            raise RuntimeError(
                f"Outbound network connection blocked in tests: host={host!r}"
            )

    def guarded_connect(self: socket.socket, address: Any) -> Any:
        _guard_address(self, address)
        return orig_connect(self, address)

    def guarded_connect_ex(self: socket.socket, address: Any) -> Any:
        _guard_address(self, address)
        return orig_connect_ex(self, address)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)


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
