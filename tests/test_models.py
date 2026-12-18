"""Tests for database tables, constraints, defaults, cascade deletes, and migrations."""

import datetime
import os
import uuid
from collections.abc import Generator

import pytest
from alembic import command
from alembic.config import Config
from dotenv import dotenv_values
from sqlalchemy import Engine, create_engine, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from jobagent.db.models import Job, RawEmail, Run, User, UserSettings

# Retrieve test database URL from environment or .env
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
    # Ensure starting clean: downgrade to base then upgrade to head
    command.downgrade(alembic_cfg, "base")
    command.upgrade(alembic_cfg, "head")

    engine = create_engine(test_db_url)
    yield engine
    engine.dispose()


@pytest.fixture
def db_session(test_engine: Engine) -> Generator[Session, None, None]:
    """Provide a transactional session for each test, rolled back afterward."""
    connection = test_engine.connect()
    transaction = connection.begin()
    session_factory = sessionmaker(bind=connection, autoflush=False, autocommit=False)
    session = session_factory()

    try:
        yield session
    finally:
        session.close()
        if transaction.is_active:
            transaction.rollback()
        connection.close()


def test_tables_exist(test_engine: Engine) -> None:
    """Test 2: After running migrations on an empty database, all five tables exist."""
    inspector = inspect(test_engine)
    tables = inspector.get_table_names()
    expected = {"users", "user_settings", "runs", "raw_emails", "jobs"}
    assert expected.issubset(set(tables))


def test_run_uniqueness(db_session: Session) -> None:
    """Test 3: Inserting two runs for the same user and date raises an integrity error."""
    user = User(email="test_user_run@example.com")
    db_session.add(user)
    db_session.flush()

    run_date = datetime.date(2026, 12, 18)
    run1 = Run(user_id=user.id, run_date=run_date, status="started")
    db_session.add(run1)
    db_session.flush()

    run2 = Run(user_id=user.id, run_date=run_date, status="started")
    db_session.add(run2)
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_email_uniqueness_same_user(db_session: Session) -> None:
    """Test 4: Inserting two raw emails with same user and Gmail message ID raises integrity error."""
    user = User(email="test_user_email_unique@example.com")
    db_session.add(user)
    db_session.flush()

    msg_id = "gmail_msg_12345"
    email1 = RawEmail(user_id=user.id, gmail_message_id=msg_id, status="unparsed")
    db_session.add(email1)
    db_session.flush()

    email2 = RawEmail(user_id=user.id, gmail_message_id=msg_id, status="unparsed")
    db_session.add(email2)
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_same_message_id_different_users_allowed(db_session: Session) -> None:
    """Test 5: Same message ID across different users is allowed."""
    user1 = User(email="test_u1@example.com")
    user2 = User(email="test_u2@example.com")
    db_session.add_all([user1, user2])
    db_session.flush()

    msg_id = "shared_message_id_999"
    email1 = RawEmail(user_id=user1.id, gmail_message_id=msg_id, status="unparsed")
    email2 = RawEmail(user_id=user2.id, gmail_message_id=msg_id, status="unparsed")
    db_session.add_all([email1, email2])
    db_session.flush()

    assert email1.id is not None
    assert email2.id is not None
    assert email1.id != email2.id


def test_user_settings_defaults(db_session: Session) -> None:
    """Test 6: A new user_settings row has the default values from Section 5.4."""
    user = User(email="test_defaults@example.com")
    db_session.add(user)
    db_session.flush()

    settings = UserSettings(user_id=user.id)
    db_session.add(settings)
    db_session.flush()
    db_session.refresh(settings)

    assert settings.retention_days == 30
    assert settings.send_empty_day_email is True
    assert settings.company_blocklist == []
    assert settings.llm_provider is None
    assert settings.llm_model is None
    assert settings.daily_llm_call_cap == 150
    assert settings.daily_fetch_cap == 100
    assert settings.sender == "gmail_smtp"
    assert settings.first_run_lookback_days == 7


def test_cascade_delete(db_session: Session) -> None:
    """Test 7: Deleting a user removes their settings, runs, raw emails, and jobs."""
    user = User(email="test_cascade@example.com")
    db_session.add(user)
    db_session.flush()

    settings = UserSettings(user_id=user.id)
    run = Run(user_id=user.id, run_date=datetime.date(2026, 12, 18), status="completed")
    db_session.add_all([settings, run])
    db_session.flush()

    email = RawEmail(
        user_id=user.id,
        run_id=run.id,
        gmail_message_id="msg_cascade_1",
        status="unparsed",
    )
    job = Job(user_id=user.id, status="parsed", title="Dev")
    db_session.add_all([email, job])
    db_session.flush()

    # Delete user directly
    db_session.delete(user)
    db_session.flush()

    # Verify rows in all child tables are deleted
    assert (
        db_session.scalar(select(UserSettings).where(UserSettings.user_id == user.id))
        is None
    )
    assert db_session.scalar(select(Run).where(Run.user_id == user.id)) is None
    assert (
        db_session.scalar(select(RawEmail).where(RawEmail.user_id == user.id)) is None
    )
    assert db_session.scalar(select(Job).where(Job.user_id == user.id)) is None


def test_migration_reversibility(alembic_cfg: Config, test_engine: Engine) -> None:
    """Test 8: Downgrade then upgrade works cleanly without errors."""
    # Downgrade to base
    command.downgrade(alembic_cfg, "base")
    inspector = inspect(test_engine)
    tables_after_downgrade = inspector.get_table_names()
    assert "users" not in tables_after_downgrade
    assert "jobs" not in tables_after_downgrade
    assert "runs" not in tables_after_downgrade
    assert "user_settings" not in tables_after_downgrade
    assert "raw_emails" not in tables_after_downgrade

    # Upgrade back to head
    command.upgrade(alembic_cfg, "head")
    inspector_reup = inspect(test_engine)
    tables_after_upgrade = inspector_reup.get_table_names()
    expected = {"users", "user_settings", "runs", "raw_emails", "jobs"}
    assert expected.issubset(set(tables_after_upgrade))
