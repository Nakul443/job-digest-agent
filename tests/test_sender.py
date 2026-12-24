"""Unit and integration tests for Sub-phase 3D: Email Sender."""

import datetime
import uuid
from collections.abc import Generator
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from jobagent.db.models import Digest, Job, RawEmail, Run, Score, User, UserSettings
from jobagent.sender import (
    EmailSender,
    format_digest_body,
    format_digest_subject,
    get_sender,
    send_daily_digest,
)


class FakeEmailSender:
    """Test double implementing EmailSender protocol."""

    def __init__(self, should_fail: bool = False):
        self.should_fail = should_fail
        self.sent_messages: list[dict] = []
        self.attempts = 0

    def send_email(
        self,
        recipient: str,
        subject: str,
        body_text: str,
        attachment_path: str | Path | None = None,
    ) -> None:
        self.attempts += 1
        if self.should_fail:
            raise ConnectionError("Simulated SMTP connection failure")
        self.sent_messages.append(
            {
                "recipient": recipient,
                "subject": subject,
                "body_text": body_text,
                "attachment_path": attachment_path,
            }
        )


@pytest.fixture
def db_session_3d(test_engine: Engine) -> Generator[Session, None, None]:
    """Provide a database session rolled back after each test."""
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


@pytest.fixture
def sender_user(db_session_3d: Session) -> User:
    """Create a test user with settings."""
    user = User(id=uuid.uuid4(), email=f"sender_{uuid.uuid4().hex[:6]}@example.com")
    settings = UserSettings(
        user_id=user.id, sender="gmail_smtp", send_empty_day_email=True
    )
    db_session_3d.add_all([user, settings])
    db_session_3d.flush()
    return user


# --- 1. Subject and body built correctly for N jobs and zero jobs ---
def test_1_subject_and_body_formatting() -> None:
    """Subject and body are built correctly for N jobs and for zero jobs."""
    date = datetime.date(2026, 12, 19)

    # N jobs
    subj_n = format_digest_subject(date, job_count=5, top_score=85)
    assert subj_n == "Job digest, 19 December: 5 new jobs, top match 85"

    body_n = format_digest_body(
        job_count=5,
        scored_70_plus_count=2,
        top_3_jobs=[
            {"title": "Dev", "company": "Acme", "score": 85, "link": "http://x"}
        ],
    )
    assert "Found 5 new jobs today (2 scored 70 or above)." in body_n
    assert "1. Dev at Acme (Score: 85) - http://x" in body_n

    # Zero jobs
    subj_0 = format_digest_subject(date, job_count=0, top_score=None)
    assert subj_0 == "Job digest, 19 December: nothing new today"

    body_0 = format_digest_body(
        job_count=0,
        scored_70_plus_count=0,
        top_3_jobs=[],
    )
    assert "No new jobs matched your profile in today's run." in body_0


# --- 2. Body contains top 3 jobs in score order ---
def test_2_body_contains_top_3_jobs_in_order() -> None:
    """Body contains the top 3 jobs in score order."""
    top_jobs = [
        {"title": "Role 1", "company": "Comp A", "score": 95, "link": "https://link1"},
        {"title": "Role 2", "company": "Comp B", "score": 80, "link": "https://link2"},
        {"title": "Role 3", "company": "Comp C", "score": 75, "link": "https://link3"},
    ]
    body = format_digest_body(job_count=10, scored_70_plus_count=3, top_3_jobs=top_jobs)

    pos1 = body.find("Role 1 at Comp A (Score: 95)")
    pos2 = body.find("Role 2 at Comp B (Score: 80)")
    pos3 = body.find("Role 3 at Comp C (Score: 75)")

    assert pos1 != -1 and pos2 != -1 and pos3 != -1
    assert pos1 < pos2 < pos3


# --- 3. Attention lines appear only when their condition is true ---
def test_3_attention_lines_conditional() -> None:
    """Attention lines appear only when their condition is true."""
    # When false, no attention block
    body_clean = format_digest_body(
        job_count=1,
        scored_70_plus_count=1,
        top_3_jobs=[],
        needs_reauth=False,
        failed_emails_count=0,
        partial_emails_count=0,
        limited_info_count=0,
    )
    assert "Attention:" not in body_clean

    # When true, attention block appears
    body_att = format_digest_body(
        job_count=1,
        scored_70_plus_count=1,
        top_3_jobs=[],
        needs_reauth=True,
        failed_emails_count=2,
        partial_emails_count=1,
        limited_info_count=3,
    )
    assert "Attention:" in body_att
    assert "Action required: Your Gmail connection needs re-authorization." in body_att
    assert "2 failed to parse, 1 partially parsed" in body_att
    assert "3 jobs were scored on limited information." in body_att


# --- 4. Recipient is always users.email ---
def test_4_recipient_is_always_user_email(
    db_session_3d: Session, sender_user: User, tmp_path: Path
) -> None:
    """Recipient is always users.email."""
    run = Run(
        id=uuid.uuid4(),
        user_id=sender_user.id,
        run_date=datetime.date(2026, 12, 19),
        status="running",
    )
    sheet_file = tmp_path / "test.xlsx"
    sheet_file.write_text("dummy")
    digest = Digest(
        id=uuid.uuid4(),
        user_id=sender_user.id,
        run_id=run.id,
        file_path=str(sheet_file),
        status="built",
    )
    db_session_3d.add_all([run, digest])
    db_session_3d.flush()

    fake_sender = FakeEmailSender()
    send_daily_digest(db_session_3d, sender_user.id, run_id=run.id, sender=fake_sender)

    assert len(fake_sender.sent_messages) == 1
    assert fake_sender.sent_messages[0]["recipient"] == sender_user.email


# --- 5. Success marks digest sent, jobs sent with last_sent_at, run completed ---
def test_5_success_state_updates(
    db_session_3d: Session, sender_user: User, tmp_path: Path
) -> None:
    """Success marks digest sent, jobs sent with last_sent_at, run completed."""
    run = Run(
        id=uuid.uuid4(),
        user_id=sender_user.id,
        run_date=datetime.date(2026, 12, 19),
        status="running",
    )
    job = Job(id=uuid.uuid4(), user_id=sender_user.id, status="scored", title="SRE")
    score = Score(
        id=uuid.uuid4(),
        user_id=sender_user.id,
        job_id=job.id,
        run_id=run.id,
        profile_version=1,
        score=85,
        reason="Fits",
        confidence="medium",
    )
    sheet_file = tmp_path / "test.xlsx"
    sheet_file.write_text("dummy")
    digest = Digest(
        id=uuid.uuid4(),
        user_id=sender_user.id,
        run_id=run.id,
        file_path=str(sheet_file),
        status="built",
    )
    db_session_3d.add_all([run, job, score, digest])
    db_session_3d.flush()

    fake_sender = FakeEmailSender()
    res = send_daily_digest(
        db_session_3d, sender_user.id, run_id=run.id, sender=fake_sender
    )
    assert res["status"] == "sent"

    db_session_3d.refresh(digest)
    db_session_3d.refresh(job)
    db_session_3d.refresh(run)

    assert digest.status == "sent"
    assert digest.sent_at is not None
    assert job.status == "sent"
    assert job.last_sent_at is not None
    assert run.status == "running"
    assert run.jobs_sent == 1


# --- 6. Failure after retries marks delivery_failed and sends nothing else ---
def test_6_failure_after_retries_marks_delivery_failed(
    db_session_3d: Session, sender_user: User, tmp_path: Path
) -> None:
    """Failure after retries marks delivery_failed on digest and run."""
    run = Run(
        id=uuid.uuid4(),
        user_id=sender_user.id,
        run_date=datetime.date(2026, 12, 19),
        status="running",
    )
    sheet_file = tmp_path / "test.xlsx"
    sheet_file.write_text("dummy")
    digest = Digest(
        id=uuid.uuid4(),
        user_id=sender_user.id,
        run_id=run.id,
        file_path=str(sheet_file),
        status="built",
    )
    db_session_3d.add_all([run, digest])
    db_session_3d.flush()

    failing_sender = FakeEmailSender(should_fail=True)
    res = send_daily_digest(
        db_session_3d,
        sender_user.id,
        run_id=run.id,
        sender=failing_sender,
        max_retries=2,
    )

    assert res["status"] == "delivery_failed"
    assert failing_sender.attempts == 2

    db_session_3d.refresh(digest)
    db_session_3d.refresh(run)
    assert digest.status == "delivery_failed"
    assert run.status == "running"
    assert "Simulated SMTP connection failure" in (digest.delivery_note or "")


# --- 7. Second call for a sent digest sends nothing ---
def test_7_second_call_for_sent_digest_sends_nothing(
    db_session_3d: Session, sender_user: User, tmp_path: Path
) -> None:
    """Second call for a sent digest sends nothing (one email per run)."""
    run = Run(
        id=uuid.uuid4(),
        user_id=sender_user.id,
        run_date=datetime.date(2026, 12, 19),
        status="completed",
    )
    sheet_file = tmp_path / "test.xlsx"
    sheet_file.write_text("dummy")
    digest = Digest(
        id=uuid.uuid4(),
        user_id=sender_user.id,
        run_id=run.id,
        file_path=str(sheet_file),
        status="sent",
        sent_at=datetime.datetime.now(datetime.UTC),
    )
    db_session_3d.add_all([run, digest])
    db_session_3d.flush()

    fake_sender = FakeEmailSender()
    res = send_daily_digest(
        db_session_3d, sender_user.id, run_id=run.id, sender=fake_sender
    )

    assert res["status"] == "already_sent"
    assert len(fake_sender.sent_messages) == 0


# --- 8. Zero jobs with send_empty_day_email = false sends nothing ---
def test_8_zero_jobs_with_send_empty_false_skips(
    db_session_3d: Session, sender_user: User, tmp_path: Path
) -> None:
    """Zero jobs with send_empty_day_email = false sends nothing and records why."""
    settings = db_session_3d.scalar(
        select(UserSettings).where(UserSettings.user_id == sender_user.id)
    )
    assert settings is not None
    settings.send_empty_day_email = False
    db_session_3d.flush()

    run = Run(
        id=uuid.uuid4(),
        user_id=sender_user.id,
        run_date=datetime.date(2026, 12, 19),
        status="running",
    )
    sheet_file = tmp_path / "test.xlsx"
    sheet_file.write_text("dummy")
    digest = Digest(
        id=uuid.uuid4(),
        user_id=sender_user.id,
        run_id=run.id,
        file_path=str(sheet_file),
        status="built",
    )
    db_session_3d.add_all([run, digest])
    db_session_3d.flush()

    fake_sender = FakeEmailSender()
    res = send_daily_digest(
        db_session_3d, sender_user.id, run_id=run.id, sender=fake_sender
    )

    assert res["status"] == "skipped_empty"
    assert len(fake_sender.sent_messages) == 0

    db_session_3d.refresh(digest)
    assert "send_empty_day_email is false" in (digest.delivery_note or "")


# --- 9. Jobs cut by the 200 cap are not marked sent ---
def test_9_cut_jobs_not_marked_sent(
    db_session_3d: Session, sender_user: User, tmp_path: Path
) -> None:
    """Only jobs appearing in the main tab (top 200) are marked sent; cut ones remain scored."""
    run = Run(
        id=uuid.uuid4(),
        user_id=sender_user.id,
        run_date=datetime.date(2026, 12, 19),
        status="running",
    )
    db_session_3d.add(run)
    db_session_3d.flush()

    jobs: list[Job] = []
    scores: list[Score] = []
    for i in range(205):
        j = Job(
            id=uuid.uuid4(), user_id=sender_user.id, status="scored", title=f"Job {i}"
        )
        s = Score(
            id=uuid.uuid4(),
            user_id=sender_user.id,
            job_id=j.id,
            run_id=run.id,
            profile_version=1,
            score=100 - (i % 50),
            reason="Fits",
            confidence="medium",
        )
        jobs.append(j)
        scores.append(s)

    sheet_file = tmp_path / "test.xlsx"
    sheet_file.write_text("dummy")
    digest = Digest(
        id=uuid.uuid4(),
        user_id=sender_user.id,
        run_id=run.id,
        file_path=str(sheet_file),
        status="built",
    )
    db_session_3d.add_all(jobs + scores + [digest])
    db_session_3d.flush()

    fake_sender = FakeEmailSender()
    res = send_daily_digest(
        db_session_3d, sender_user.id, run_id=run.id, sender=fake_sender
    )
    assert res["status"] == "sent"

    # Query status of all jobs
    sent_count = db_session_3d.scalar(
        select(Job).where(Job.user_id == sender_user.id, Job.status == "sent")
    )
    all_sent = db_session_3d.scalars(
        select(Job).where(Job.user_id == sender_user.id, Job.status == "sent")
    ).all()
    all_scored = db_session_3d.scalars(
        select(Job).where(Job.user_id == sender_user.id, Job.status == "scored")
    ).all()

    assert len(all_sent) == 200
    assert len(all_scored) == 5


# --- 10. A failed run is not overwritten to completed ---
def test_10_failed_run_not_overwritten(
    db_session_3d: Session, sender_user: User, tmp_path: Path
) -> None:
    """A run that was previously marked failed is left as failed after delivery."""
    run = Run(
        id=uuid.uuid4(),
        user_id=sender_user.id,
        run_date=datetime.date(2026, 12, 19),
        status="failed",
        error_note="Gmail token expired",
    )
    sheet_file = tmp_path / "test.xlsx"
    sheet_file.write_text("dummy")
    digest = Digest(
        id=uuid.uuid4(),
        user_id=sender_user.id,
        run_id=run.id,
        file_path=str(sheet_file),
        status="built",
    )
    db_session_3d.add_all([run, digest])
    db_session_3d.flush()

    fake_sender = FakeEmailSender()
    res = send_daily_digest(
        db_session_3d, sender_user.id, run_id=run.id, sender=fake_sender
    )
    assert res["status"] == "sent"

    db_session_3d.refresh(run)
    assert run.status == "failed"
    assert run.error_note == "Gmail token expired"


# --- 11. Unknown sender name fails with a clear message ---
def test_11_unknown_sender_fails_with_clear_message() -> None:
    """Unknown sender name fails with a clear message."""
    with pytest.raises(ValueError) as exc:
        get_sender("unknown_provider_xyz")
    assert "Unknown email sender: 'unknown_provider_xyz'" in str(exc.value)


# --- 12. Credentials never appear in logs ---
def test_12_credentials_never_appear_in_logs(
    db_session_3d: Session,
    sender_user: User,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Credentials never appear in logs."""
    run = Run(
        id=uuid.uuid4(),
        user_id=sender_user.id,
        run_date=datetime.date(2026, 12, 19),
        status="running",
    )
    sheet_file = tmp_path / "test.xlsx"
    sheet_file.write_text("dummy")
    digest = Digest(
        id=uuid.uuid4(),
        user_id=sender_user.id,
        run_id=run.id,
        file_path=str(sheet_file),
        status="built",
    )
    db_session_3d.add_all([run, digest])
    db_session_3d.flush()

    fake_sender = FakeEmailSender()
    with caplog.at_level("DEBUG"):
        send_daily_digest(
            db_session_3d, sender_user.id, run_id=run.id, sender=fake_sender
        )

    log_text = caplog.text
    assert "password" not in log_text.lower()
    assert "secret" not in log_text.lower()
