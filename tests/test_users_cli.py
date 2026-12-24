"""Unit tests for Fix 5: create-user, list-users, and unified --user-id / --user-email CLI resolution."""

import uuid
from collections.abc import Generator

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from jobagent.cli import build_parser, resolve_user_from_args
from jobagent.db.models import User, UserSettings
from jobagent.users import create_user_with_settings, list_all_users, resolve_user


@pytest.fixture
def db_session_users(test_engine) -> Generator[Session, None, None]:
    session = Session(bind=test_engine)
    yield session
    session.rollback()
    session.close()


def test_create_user_creates_defaults_and_is_idempotent(
    db_session_users: Session,
) -> None:
    """create-user creates both users and user_settings with defaults; rerunning does not duplicate."""
    email1 = f"create1_{uuid.uuid4().hex[:8]}@example.com"
    email2 = f"create2_{uuid.uuid4().hex[:8]}@example.com"

    try:
        u1, created1 = create_user_with_settings(db_session_users, email1)
        assert created1 is True
        assert u1.status == "incomplete"

        s1 = db_session_users.get(UserSettings, u1.id)
        assert s1 is not None
        assert s1.retention_days == 30
        assert s1.daily_llm_call_cap == 150
        assert s1.daily_fetch_cap == 100

        # Rerun does not duplicate
        u1_again, created_again = create_user_with_settings(db_session_users, email1)
        assert created_again is False
        assert u1_again.id == u1.id

        # Second user is independent
        u2, created2 = create_user_with_settings(db_session_users, email2)
        assert created2 is True
        assert u2.id != u1.id

        all_users = list_all_users(db_session_users)
        ids = {u.id for u in all_users}
        assert u1.id in ids and u2.id in ids
    finally:
        for em in (email1, email2):
            u = db_session_users.scalar(select(User).where(User.email == em))
            if u:
                db_session_users.delete(u)
        db_session_users.commit()


USER_COMMANDS_WITH_REQUIRED_EXTRA_ARGS = [
    ("auth", []),
    ("ingest", []),
    ("parse", []),
    ("normalize", []),
    ("fetch", []),
    ("profile", ["--file", "p.json"]),
    ("score", []),
    ("digest", []),
    ("send", []),
    ("llm-check", []),
    ("set-llm-key", []),
    ("set-llm-settings", []),
    ("confirm-profile", []),
    ("onboard", []),
    ("dispatch", []),
    ("set-run-time", ["--clear"]),
    ("activate-user", []),
    ("deactivate-user", []),
    ("history", []),
    ("answers-init", []),
    ("answers-set", ["--key", "k", "--patterns", "p", "--answer", "a"]),
    ("answers-list", []),
    ("answers-delete", ["--key", "k"]),
    ("list-jobs", []),
    ("mark", ["--job-id", str(uuid.uuid4()), "--status", "applied"]),
    ("cheat-sheet", ["--link", "https://example.com"]),
    ("prefill-llm-demo", []),
    ("fill-demo", ["--url", "https://boards.greenhouse.io/acme/jobs/1"]),
    ("prefill", ["--link", "https://boards.greenhouse.io/acme/jobs/1"]),
]


@pytest.mark.parametrize("cmd,extra", USER_COMMANDS_WITH_REQUIRED_EXTRA_ARGS)
def test_every_user_command_accepts_both_id_and_email(cmd: str, extra: list[str]) -> None:
    """Every user-scoped command accepts both --user-id and --user-email."""
    parser = build_parser()
    uid = str(uuid.uuid4())
    email = "user@example.com"

    args_by_id = parser.parse_args([cmd, "--user-id", uid, *extra])
    assert args_by_id.user_id == uid

    args_by_email = parser.parse_args([cmd, "--user-email", email, *extra])
    assert args_by_email.user_email == email


def test_legacy_aliases_still_work() -> None:
    """Legacy --email alias and positional email on activate/deactivate continue to work."""
    parser = build_parser()
    assert parser.parse_args(["set-run-time", "--email", "a@b.com", "--clear"]).user_email == "a@b.com"
    assert parser.parse_args(["history", "--email", "a@b.com"]).user_email == "a@b.com"
    assert parser.parse_args(["activate-user", "a@b.com"]).email == "a@b.com"
    assert parser.parse_args(["deactivate-user", "a@b.com"]).email == "a@b.com"


def test_unknown_user_produces_clear_message(
    db_session_users: Session, capsys: pytest.CaptureFixture[str]
) -> None:
    """Unknown user raises clear ValueError / exits cleanly without stack trace."""
    with pytest.raises(ValueError, match="User not found for email 'missing@example.com'"):
        resolve_user(db_session_users, user_email="missing@example.com")

    parser = build_parser()
    args = parser.parse_args(["history", "--user-email", "missing@example.com"])
    with pytest.raises(SystemExit) as exc_info:
        resolve_user_from_args(db_session_users, args)
    assert exc_info.value.code == 1
    captured = capsys.readouterr()
    assert "User not found for email 'missing@example.com'" in captured.err
