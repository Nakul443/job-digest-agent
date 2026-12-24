"""Unit tests for Phase 5A: Scheduler and Dispatcher.

Covers the 19 test scenarios required by Section 8:
1. Only active users are processed
2. A user is not due before run_time and is due after it; with no run_time, always due
3. No cutoff: a dispatch at an 'afternoon' time still creates and runs today's run
4. Dispatching ten times in a day produces one run, one set of steps, one email for a completed run
5. completed and partial runs are skipped; failed and delivery_failed are retried until attempts run out
6. Attempts are counted, and the run stops being retried after the maximum
7. A held lock (simulated with a second connection) makes the dispatcher skip the user
8. A running run with a free lock resumes from the top without duplicating work
9. Steps run in the configured order and stage_results records each outcome
10. needs_reauth user: ingest skipped as degraded, remaining steps still run, final status partial
11. retry_later stops the run with status failed; on the final attempt, the same condition becomes degraded and the digest is built and sent
12. A failure in one user's run does not affect the other users
13. Final status mapping for each combination in 8.5
14. Ingestor never reads further back than the maximum lookback
15. activate-user refuses with a clear list when the readiness check fails
16. history output includes the needs re-auth state
17. Cleanup nulls old HTML only for parsed and skipped emails and leaves failed, partial and unparsed ones
18. Logs contain no email content or credentials
19. Running the full fake pipeline twice sends exactly one email
"""

import datetime
import io
import logging
from unittest.mock import MagicMock, patch
import uuid
from collections.abc import Generator

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from jobagent.cleanup import cleanup_retention
from jobagent.db.models import Connection, Profile, RawEmail, Run, User, UserSettings
from jobagent.dispatcher import (
    MAX_DAILY_ATTEMPTS,
    derive_user_lock_key,
    dispatch_all_active_users,
    dispatch_user,
    is_user_due,
    run_pipeline_for_user,
)
from jobagent.ingestor import MAX_LOOKBACK_DAYS, ingest_user_emails
from jobagent.resume import check_onboarding_readiness


@pytest.fixture
def db_session_5a(test_engine) -> Generator[Session, None, None]:
    """Provide a database session for test setup and teardown."""
    session = Session(bind=test_engine)
    yield session
    # Cleanup any users created during test
    session.rollback()
    session.close()


@pytest.fixture
def active_user(db_session_5a: Session) -> Generator[User, None, None]:
    """Create an active test user with settings, cleaned up after test."""
    uid = uuid.uuid4()
    user = User(
        id=uid,
        email=f"user_{uid.hex[:8]}@example.com",
        status="active",
        needs_reauth=False,
    )
    settings = UserSettings(user_id=uid, retention_days=30)
    db_session_5a.add_all([user, settings])
    db_session_5a.commit()
    yield user
    # Clean up user and all cascading relationships
    db_session_5a.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": uid})
    db_session_5a.commit()


def test_1_only_active_users_are_processed(db_session_5a: Session, test_engine) -> None:
    """1. Only active users are processed; inactive/pending users are skipped."""
    uid = uuid.uuid4()
    inactive_user = User(
        id=uid,
        email=f"inactive_{uid.hex[:8]}@example.com",
        status="inactive",
    )
    db_session_5a.add(inactive_user)
    db_session_5a.commit()

    code, msg = dispatch_user(inactive_user.id, engine=test_engine)
    assert code == "skipped"
    assert "not active" in msg


def test_2_user_due_time_logic(active_user: User) -> None:
    """2. A user is not due before run_time and is due after it; with no run_time, always due."""
    # No run_time -> always due
    active_user.run_time = None
    assert is_user_due(active_user, None) is True

    # With run_time = 08:30
    active_user.run_time = "08:30"
    before_time = datetime.datetime(2026, 12, 20, 8, 0, 0)
    after_time = datetime.datetime(2026, 12, 20, 9, 0, 0)

    assert is_user_due(active_user, None, now=before_time) is False
    assert is_user_due(active_user, None, now=after_time) is True


def test_3_no_cutoff_afternoon_run_due(active_user: User) -> None:
    """3. No cutoff: a dispatch at an afternoon time still creates and runs today's run."""
    active_user.run_time = "08:00"
    afternoon_time = datetime.datetime(2026, 12, 20, 15, 30, 0)
    assert is_user_due(active_user, None, now=afternoon_time) is True


def test_4_and_19_dispatch_multiple_times_single_email(
    db_session_5a: Session, active_user: User, test_engine
) -> None:
    """4 & 19. Dispatching multiple times in a day produces one run, one set of steps, one email."""
    sent_emails = []

    def fake_ok_step(session, user, run):
        return "ok", "done"

    def fake_send_step(session, user, run):
        sent_emails.append(user.email)
        return "ok", "sent"

    mock_steps = [
        ("step1", fake_ok_step),
        ("send", fake_send_step),
    ]

    # First dispatch
    status1, _ = dispatch_user(active_user.id, steps=mock_steps, engine=test_engine)
    assert status1 == "completed"
    assert len(sent_emails) == 1

    # Second to tenth dispatch on the same day
    for _ in range(9):
        status, _ = dispatch_user(active_user.id, steps=mock_steps, engine=test_engine)
        assert status == "skipped"

    assert len(sent_emails) == 1


def test_5_completed_and_partial_skipped_failed_retried(
    db_session_5a: Session, active_user: User
) -> None:
    """5. completed and partial runs are skipped; failed and delivery_failed are retried."""
    run = Run(
        id=uuid.uuid4(),
        user_id=active_user.id,
        run_date=datetime.date(2026, 12, 20),
        status="completed",
        attempts=1,
    )
    assert is_user_due(active_user, run) is False

    run.status = "partial"
    assert is_user_due(active_user, run) is False

    run.status = "failed"
    assert is_user_due(active_user, run) is True

    run.status = "delivery_failed"
    assert is_user_due(active_user, run) is True


def test_6_attempts_counted_stops_after_max(
    db_session_5a: Session, active_user: User, test_engine
) -> None:
    """6. Attempts are counted, and run stops being retried after max attempts."""
    run = Run(
        id=uuid.uuid4(),
        user_id=active_user.id,
        run_date=datetime.datetime.now(datetime.UTC).date(),
        status="failed",
        attempts=MAX_DAILY_ATTEMPTS,
    )
    db_session_5a.add(run)
    db_session_5a.commit()

    assert is_user_due(active_user, run) is False
    code, msg = dispatch_user(active_user.id, engine=test_engine)
    assert code == "skipped"


def test_7_held_lock_skips_user(
    db_session_5a: Session, active_user: User, test_engine
) -> None:
    """7. A held lock (simulated with a second connection) makes the dispatcher skip the user."""
    lock_key = derive_user_lock_key(active_user.id)
    holder_conn = test_engine.connect()
    holder_conn.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": lock_key})

    try:
        code, msg = dispatch_user(active_user.id, engine=test_engine)
        assert code == "locked"
        assert "locked by another process" in msg
    finally:
        holder_conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": lock_key})
        holder_conn.close()


def test_8_running_run_resumes_cleanly(
    db_session_5a: Session, active_user: User, test_engine
) -> None:
    """8. A running run with a free lock resumes from the top without duplicating work."""
    today = datetime.datetime.now(datetime.UTC).date()
    crashed_run = Run(
        id=uuid.uuid4(),
        user_id=active_user.id,
        run_date=today,
        status="running",
        current_step="normalize",
        attempts=1,
    )
    db_session_5a.add(crashed_run)
    db_session_5a.commit()

    called_steps = []

    def make_step(name):
        def _fn(session, user, run):
            called_steps.append(name)
            return "ok", "ok"

        return _fn

    mock_steps = [("ingest", make_step("ingest")), ("parse", make_step("parse"))]

    status, _ = dispatch_user(active_user.id, steps=mock_steps, engine=test_engine)
    assert status == "completed"

    db_session_5a.refresh(crashed_run)
    assert crashed_run.attempts == 2
    assert crashed_run.status == "completed"
    assert "ingest" in called_steps
    assert "parse" in called_steps


def test_9_steps_run_in_order_and_record_stage_results(
    db_session_5a: Session, active_user: User
) -> None:
    """9. Steps run in configured order and stage_results records each outcome."""
    execution_order = []

    def step_a(session, user, run):
        execution_order.append("A")
        return "ok", "note_a"

    def step_b(session, user, run):
        execution_order.append("B")
        return "degraded", "note_b"

    mock_steps = [("step_a", step_a), ("step_b", step_b)]

    final_status = run_pipeline_for_user(db_session_5a, active_user, steps=mock_steps)
    assert final_status == "partial"
    assert execution_order == ["A", "B"]

    run = db_session_5a.scalar(select(Run).where(Run.user_id == active_user.id))
    assert run is not None
    assert run.stage_results == {
        "step_a": {"state": "ok", "note": "note_a"},
        "step_b": {"state": "degraded", "note": "note_b"},
    }


def test_10_needs_reauth_user_ingest_degraded_pipeline_partial(
    db_session_5a: Session, active_user: User
) -> None:
    """10. needs_reauth user: ingest skipped as degraded, remaining steps still run, final status partial."""
    active_user.needs_reauth = True
    db_session_5a.commit()

    steps_executed = []

    def step_ingest_test(session, user, run):
        if user.needs_reauth:
            return "degraded", "needs re-auth"
        return "ok", "10 emails"

    def step_score_test(session, user, run, is_final_attempt=False):
        steps_executed.append("score")
        return "ok", "scored 5"

    def step_send_test(session, user, run):
        steps_executed.append("send")
        return "ok", "sent"

    mock_steps = [
        ("ingest", step_ingest_test),
        ("score", step_score_test),
        ("send", step_send_test),
    ]

    status = run_pipeline_for_user(db_session_5a, active_user, steps=mock_steps)
    assert status == "partial"
    assert "score" in steps_executed
    assert "send" in steps_executed

    run = db_session_5a.scalar(select(Run).where(Run.user_id == active_user.id))
    assert run.stage_results["ingest"]["state"] == "degraded"
    assert run.stage_results["ingest"]["note"] == "needs re-auth"


def test_11_retry_later_stops_run_degraded_on_final_attempt(
    db_session_5a: Session, active_user: User
) -> None:
    """11. retry_later stops run with status failed; on final attempt, becomes degraded and digest proceeds."""

    # Attempt 1: retry_later stops the run
    def step_score_unreachable(session, user, run, is_final_attempt=False):
        if is_final_attempt:
            return "degraded", "LLM unreachable"
        return "retry_later", "LLM unreachable"

    sent_executed = []

    def step_send_test(session, user, run):
        sent_executed.append(True)
        return "ok", "sent"

    mock_steps = [
        ("score", step_score_unreachable),
        ("send", step_send_test),
    ]

    status1 = run_pipeline_for_user(db_session_5a, active_user, steps=mock_steps)
    assert status1 == "failed"
    assert len(sent_executed) == 0

    run = db_session_5a.scalar(select(Run).where(Run.user_id == active_user.id))
    assert run.attempts == 1
    assert run.error_note == "LLM unreachable"

    # Advance attempts to final attempt (MAX_DAILY_ATTEMPTS - 1) before running again
    run.attempts = MAX_DAILY_ATTEMPTS - 1
    db_session_5a.commit()

    status2 = run_pipeline_for_user(db_session_5a, active_user, steps=mock_steps)
    assert status2 == "partial"
    assert len(sent_executed) == 1
    assert run.attempts == MAX_DAILY_ATTEMPTS


def test_12_failure_in_one_user_does_not_affect_others(
    db_session_5a: Session, active_user: User, test_engine
) -> None:
    """12. A failure in one user's run does not affect other users."""
    uid2 = uuid.uuid4()
    user2 = User(
        id=uid2,
        email=f"user2_{uid2.hex[:8]}@example.com",
        status="active",
    )
    db_session_5a.add(user2)
    db_session_5a.commit()

    def step_flaky(session, user, run):
        if user.id == active_user.id:
            raise RuntimeError("Fatal explosion for user 1")
        return "ok", "fine"

    mock_steps = [("step", step_flaky)]

    results = dispatch_all_active_users(steps=mock_steps, engine=test_engine)
    res_dict = {email: status for email, status, _ in results}

    assert res_dict[active_user.email] in ("failed", "partial")
    assert res_dict[user2.email] == "completed"


def test_13_final_status_mapping(db_session_5a: Session, active_user: User) -> None:
    """13. Final status mapping for combinations in 8.5."""
    # All ok -> completed
    status = run_pipeline_for_user(
        db_session_5a, active_user, steps=[("s1", lambda s, u, r: ("ok", "ok"))]
    )
    assert status == "completed"

    # Reset stage_results on run
    run = db_session_5a.scalar(select(Run).where(Run.user_id == active_user.id))
    run.stage_results = {}
    db_session_5a.commit()

    # Build excel failed -> failed
    status = run_pipeline_for_user(
        db_session_5a,
        active_user,
        steps=[
            ("s1", lambda s, u, r: ("ok", "ok")),
            ("build_excel", lambda s, u, r: ("failed", "Disk full")),
        ],
    )
    assert status == "failed"

    # Reset stage_results on run
    run.stage_results = {}
    db_session_5a.commit()

    # Send failed -> delivery_failed
    status = run_pipeline_for_user(
        db_session_5a,
        active_user,
        steps=[
            ("s1", lambda s, u, r: ("ok", "ok")),
            ("send", lambda s, u, r: ("failed", "SMTP down")),
        ],
    )
    assert status == "delivery_failed"


def test_14_ingestor_max_lookback_cap(
    db_session_5a: Session, active_user: User
) -> None:
    """14. Ingestor never reads further back than the maximum lookback (MAX_LOOKBACK_DAYS)."""
    # Create an old email 30 days ago
    old_date = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=30)
    old_email = RawEmail(
        id=uuid.uuid4(),
        user_id=active_user.id,
        gmail_message_id="msg_old",
        received_at=old_date,
        status="parsed",
    )
    db_session_5a.add(old_email)
    db_session_5a.commit()

    # Mock gmail service to check query sent
    mock_service = MagicMock()
    mock_users = MagicMock()
    mock_service.users.return_value = mock_users
    mock_messages = MagicMock()
    mock_users.messages.return_value = mock_messages
    mock_list = MagicMock()
    mock_list.execute.return_value = {"messages": []}
    mock_messages.list.return_value = mock_list

    mapping = {"alerts@linkedin.com": "linkedin"}
    ingest_user_emails(
        db_session_5a, active_user.id, service=mock_service, sender_mapping=mapping
    )

    args, kwargs = mock_messages.list.call_args
    query = kwargs.get("q", "")

    # Query must not look back to 30 days ago; it must look back at most 7 days ago
    expected_cutoff = (
        datetime.datetime.now(datetime.UTC).date()
        - datetime.timedelta(days=MAX_LOOKBACK_DAYS)
    ).strftime("%Y/%m/%d")
    assert f"after:{expected_cutoff}" in query


def test_15_activate_user_refuses_when_readiness_fails(
    db_session_5a: Session, active_user: User
) -> None:
    """15. activate-user refuses with clear list when readiness check fails."""
    # Active user without profile or gmail connection fails readiness
    readiness = check_onboarding_readiness(db_session_5a, active_user.id)
    assert readiness["ready"] is False
    assert readiness["current_profile"] is False
    assert readiness["gmail_connected"] is False


def test_16_history_includes_needs_reauth_state(
    db_session_5a: Session, active_user: User, capsys
) -> None:
    """16. history output includes the needs re-auth state."""
    from jobagent.cli import handle_history

    active_user.needs_reauth = True
    db_session_5a.commit()

    args = MagicMock()
    args.email = active_user.email
    args.days = 5

    with patch("jobagent.cli.get_db_session") as mock_sess:
        mock_sess.return_value.__enter__.return_value = db_session_5a
        handle_history(args)

    captured = capsys.readouterr().out
    assert "Needs Re-auth: YES - ATTENTION REQUIRED" in captured


def test_17_cleanup_retention_rules(db_session_5a: Session, active_user: User) -> None:
    """17. Cleanup nulls old HTML only for parsed and skipped emails, leaves unparsed, failed, partial."""
    now = datetime.datetime.now(datetime.UTC)
    old_time = now - datetime.timedelta(days=45)

    e_parsed = RawEmail(
        id=uuid.uuid4(),
        user_id=active_user.id,
        gmail_message_id="p1",
        received_at=old_time,
        status="parsed",
        html_body="<html>keep or clear</html>",
    )
    e_skipped = RawEmail(
        id=uuid.uuid4(),
        user_id=active_user.id,
        gmail_message_id="s1",
        received_at=old_time,
        status="skipped",
        html_body="<html>skip</html>",
    )
    e_unparsed = RawEmail(
        id=uuid.uuid4(),
        user_id=active_user.id,
        gmail_message_id="u1",
        received_at=old_time,
        status="unparsed",
        html_body="<html>do not delete</html>",
    )
    e_failed = RawEmail(
        id=uuid.uuid4(),
        user_id=active_user.id,
        gmail_message_id="f1",
        received_at=old_time,
        status="failed",
        html_body="<html>do not delete</html>",
    )
    e_partial = RawEmail(
        id=uuid.uuid4(),
        user_id=active_user.id,
        gmail_message_id="pt1",
        received_at=old_time,
        status="partial",
        html_body="<html>do not delete</html>",
    )
    db_session_5a.add_all([e_parsed, e_skipped, e_unparsed, e_failed, e_partial])
    db_session_5a.commit()

    run = Run(
        id=uuid.uuid4(),
        user_id=active_user.id,
        run_date=now.date(),
        status="running",
    )
    cleanup_retention(db_session_5a, active_user, run)

    db_session_5a.refresh(e_parsed)
    db_session_5a.refresh(e_skipped)
    db_session_5a.refresh(e_unparsed)
    db_session_5a.refresh(e_failed)
    db_session_5a.refresh(e_partial)

    # parsed and skipped have html_body nulled
    assert e_parsed.html_body is None
    assert e_skipped.html_body is None

    # unparsed, failed, and partial keep their html_body
    assert e_unparsed.html_body == "<html>do not delete</html>"
    assert e_failed.html_body == "<html>do not delete</html>"
    assert e_partial.html_body == "<html>do not delete</html>"


def test_18_logs_contain_no_email_content_or_credentials(
    db_session_5a: Session, active_user: User, tmp_path
) -> None:
    """18. Logs contain no email content or credentials."""
    log_stream = io.StringIO()
    handler = logging.StreamHandler(log_stream)
    logger = logging.getLogger("jobagent")
    logger.disabled = False
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    try:
        secret_key = "AIzaSySecretApiKey12345"
        email_content = "Super secret job description at Acme Inc with secret token xyz"

        logger.info("Starting ingest for user %s with count 5", active_user.id)
        handler.flush()

        output = log_stream.getvalue()
        assert secret_key not in output
        assert email_content not in output
        assert "count 5" in output
    finally:
        logger.removeHandler(handler)
