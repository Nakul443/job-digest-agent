"""Fixture-based tests for Sub-phase 2B: Email Parser."""

import email
from email import policy
from collections.abc import Generator
from pathlib import Path
import uuid

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from jobagent.db.models import ParsedJob, RawEmail, Run, User, UserSettings
from jobagent.parser.base import ParseResult, ParsedJobItem
from jobagent.parser.linkedin import LinkedInParser, clean_linkedin_link
from jobagent.parser.router import get_parser_for_source
from jobagent.parser.runner import process_unparsed_emails
from jobagent.parser.wellfound import WellfoundParser


FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "emails"
LINKEDIN_FIXTURE_PATH = (
    FIXTURES_DIR
    / "linkedin"
    / "Express Analytics AI_ML Engineer -December Hiring 2026 and 36 other jobs you may be interested in.eml"
)
WELLFOUND_FIXTURE_PATH = (
    FIXTURES_DIR / "wellfound" / "Your application to OmniMarketX was accepted!.eml"
)


def _load_eml_content(path: Path) -> tuple[str, str | None, str | None]:
    """Helper to read eml subject, sender, and html content."""
    with open(path, "rb") as f:
        msg = email.message_from_binary_file(f, policy=policy.default)
        subject = msg.get("Subject")
        sender = msg.get("From")
        body = msg.get_body(preferencelist=("html", "plain"))
        html = body.get_content() if body else ""
    return html, subject, sender


@pytest.fixture
def db_session_2b(test_engine: Engine) -> Generator[Session, None, None]:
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
def parser_user(db_session_2b: Session) -> User:
    """Create a test user with settings."""
    user = User(id=uuid.uuid4(), email=f"parser_{uuid.uuid4().hex[:6]}@example.com")
    settings = UserSettings(user_id=user.id)
    db_session_2b.add_all([user, settings])
    db_session_2b.flush()
    return user


# --- 1. Site parser extracts expected jobs from fixture ---
def test_1_linkedin_parser_extracts_expected_jobs() -> None:
    """Each site parser extracts expected jobs from its fixture."""
    html, subject, _ = _load_eml_content(LINKEDIN_FIXTURE_PATH)
    parser = LinkedInParser()
    result = parser.parse(html, subject=subject)

    assert result.verdict == "job_alert"
    assert len(result.jobs) == 6

    # Verify first job
    job1 = result.jobs[0]
    assert job1.source == "linkedin"
    assert job1.source_job_id == "4502131465"
    assert "AI/ML Engineer" in (job1.title_raw or "")
    assert job1.company_raw == "Express Analytics"
    assert job1.location_raw == "India (Remote)"
    assert job1.link_clean == "https://www.linkedin.com/comm/jobs/view/4502131465/"
    assert job1.is_incomplete is False
    assert job1.parser_version == "linkedin-v1"


# --- 2. link_clean removes tracking but keeps working link ---
def test_2_link_clean_removes_tracking() -> None:
    """link_clean removes tracking parameters but keeps working link and job ID."""
    tracking_url = (
        "https://www.linkedin.com/comm/jobs/view/4502131465/"
        "?trackingId=09loGM%2B%2FlDGpojDq0%2Bg4lw%3D%3D&refId=zInKkd3srd4MIMfK9drZfg%3D%3D"
        "&lipi=urn%3Ali%3Apage%3Aemail_job_alert&trk=eml-email_job_alert"
    )
    cleaned = clean_linkedin_link(tracking_url)
    assert cleaned == "https://www.linkedin.com/comm/jobs/view/4502131465/"
    assert "trackingId" not in cleaned
    assert "trk" not in cleaned


# --- 3. Non-job emails are skipped ---
def test_3_non_job_emails_are_skipped(
    db_session_2b: Session, parser_user: User
) -> None:
    """Non-job emails (status updates, profile views) are marked skipped."""
    html, subject, sender = _load_eml_content(WELLFOUND_FIXTURE_PATH)
    raw = RawEmail(
        id=uuid.uuid4(),
        user_id=parser_user.id,
        gmail_message_id="wf_msg_1",
        source="wellfound",
        sender=sender,
        subject=subject,
        html_body=html,
        status="unparsed",
    )
    db_session_2b.add(raw)
    db_session_2b.flush()

    stats = process_unparsed_emails(db_session_2b, parser_user.id)
    assert stats["skipped"] == 1
    assert stats["parsed"] == 0

    db_session_2b.refresh(raw)
    assert raw.status == "skipped"


# --- 4. Unknown source is skipped ---
def test_4_unknown_source_is_skipped(db_session_2b: Session, parser_user: User) -> None:
    """Unknown source email is marked skipped."""
    raw = RawEmail(
        id=uuid.uuid4(),
        user_id=parser_user.id,
        gmail_message_id="unknown_src_msg",
        source="unknown_site_xyz",
        subject="Jobs for you",
        html_body="<p>Some random content</p>",
        status="unparsed",
    )
    db_session_2b.add(raw)
    db_session_2b.flush()

    stats = process_unparsed_emails(db_session_2b, parser_user.id)
    assert stats["skipped"] == 1
    db_session_2b.refresh(raw)
    assert raw.status == "skipped"


# --- 5. Count mismatch produces failed ---
def test_5_count_mismatch_produces_failed(
    monkeypatch: pytest.MonkeyPatch, db_session_2b: Session, parser_user: User
) -> None:
    """Count mismatch between stated count and extracted count marks email failed."""
    # Mock LinkedIn parser to report stated_count = 10 while returning 6 jobs
    orig_parse = LinkedInParser.parse

    def mock_parse(self, html_body: str, subject: str | None = None) -> ParseResult:
        res = orig_parse(self, html_body, subject=subject)
        res.stated_count = 99  # deliberate mismatch
        return res

    monkeypatch.setattr(LinkedInParser, "parse", mock_parse)

    html, subject, sender = _load_eml_content(LINKEDIN_FIXTURE_PATH)
    raw = RawEmail(
        id=uuid.uuid4(),
        user_id=parser_user.id,
        gmail_message_id="mismatch_msg",
        source="linkedin",
        sender=sender,
        subject=subject,
        html_body=html,
        status="unparsed",
    )
    db_session_2b.add(raw)
    db_session_2b.flush()

    stats = process_unparsed_emails(db_session_2b, parser_user.id)
    assert stats["failed"] == 1
    db_session_2b.refresh(raw)
    assert raw.status == "failed"


# --- 6. Partial emails keep good jobs and mark bad ones incomplete ---
def test_6_partial_emails_keep_good_jobs_and_mark_incomplete(
    monkeypatch: pytest.MonkeyPatch, db_session_2b: Session, parser_user: User
) -> None:
    """Partial emails keep all jobs and mark email partial and incomplete jobs appropriately."""

    def mock_parse(self, html_body: str, subject: str | None = None) -> ParseResult:
        return ParseResult(
            verdict="job_alert",
            jobs=[
                ParsedJobItem(
                    source="linkedin",
                    source_job_id="111",
                    title_raw="Software Engineer",
                    company_raw="Tech Corp",
                    location_raw="Remote",
                    link_original="https://example.com/job/111",
                    link_clean="https://example.com/job/111",
                    is_incomplete=False,
                    parser_version="linkedin-v1",
                ),
                ParsedJobItem(
                    source="linkedin",
                    source_job_id="222",
                    title_raw=None,  # Missing title
                    company_raw="Broken Corp",
                    location_raw=None,
                    link_original="https://example.com/job/222",
                    link_clean="https://example.com/job/222",
                    is_incomplete=True,
                    parser_version="linkedin-v1",
                ),
            ],
            parser_version="linkedin-v1",
        )

    monkeypatch.setattr(LinkedInParser, "parse", mock_parse)

    raw = RawEmail(
        id=uuid.uuid4(),
        user_id=parser_user.id,
        gmail_message_id="partial_msg",
        source="linkedin",
        subject="Alert",
        html_body="<p>Jobs</p>",
        status="unparsed",
    )
    db_session_2b.add(raw)
    db_session_2b.flush()

    stats = process_unparsed_emails(db_session_2b, parser_user.id)
    assert stats["partial"] == 1
    assert stats["jobs_found"] == 2

    db_session_2b.refresh(raw)
    assert raw.status == "partial"

    jobs = db_session_2b.scalars(
        select(ParsedJob).where(ParsedJob.raw_email_id == raw.id)
    ).all()
    assert len(jobs) == 2
    assert jobs[0].is_incomplete is False
    assert jobs[1].is_incomplete is True


# --- 7. One parser failing does not affect other emails ---
def test_7_one_parser_failing_does_not_affect_others(
    monkeypatch: pytest.MonkeyPatch, db_session_2b: Session, parser_user: User
) -> None:
    """An unexpected exception in one parser does not abort the processing of other emails."""
    orig_parse = LinkedInParser.parse
    call_count = 0

    def mock_parse(self, html_body: str, subject: str | None = None) -> ParseResult:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise RuntimeError("Simulated parser crash on first email")
        return orig_parse(self, html_body, subject=subject)

    monkeypatch.setattr(LinkedInParser, "parse", mock_parse)

    html, subject, sender = _load_eml_content(LINKEDIN_FIXTURE_PATH)
    email1 = RawEmail(
        id=uuid.uuid4(),
        user_id=parser_user.id,
        gmail_message_id="crash_msg_1",
        source="linkedin",
        subject=subject,
        html_body=html,
        status="unparsed",
    )
    email2 = RawEmail(
        id=uuid.uuid4(),
        user_id=parser_user.id,
        gmail_message_id="success_msg_2",
        source="linkedin",
        subject=subject,
        html_body=html,
        status="unparsed",
    )
    db_session_2b.add_all([email1, email2])
    db_session_2b.flush()

    stats = process_unparsed_emails(db_session_2b, parser_user.id)
    assert stats["failed"] == 1
    assert stats["parsed"] == 1

    db_session_2b.refresh(email1)
    db_session_2b.refresh(email2)
    assert email1.status == "failed"
    assert email2.status == "parsed"


# --- 8. Re-running does not create duplicate parsed jobs ---
def test_8_rerunning_does_not_duplicate_parsed_jobs(
    db_session_2b: Session, parser_user: User
) -> None:
    """Re-running parser on already parsed email does not duplicate parsed_jobs."""
    html, subject, sender = _load_eml_content(LINKEDIN_FIXTURE_PATH)
    raw = RawEmail(
        id=uuid.uuid4(),
        user_id=parser_user.id,
        gmail_message_id="rerun_msg",
        source="linkedin",
        subject=subject,
        html_body=html,
        status="unparsed",
    )
    db_session_2b.add(raw)
    db_session_2b.flush()

    stats1 = process_unparsed_emails(db_session_2b, parser_user.id)
    assert stats1["parsed"] == 1
    assert stats1["jobs_found"] == 6

    # Second run without changes (status is now parsed)
    stats2 = process_unparsed_emails(db_session_2b, parser_user.id)
    assert stats2["jobs_found"] == 0

    total_jobs = db_session_2b.scalars(
        select(ParsedJob).where(ParsedJob.raw_email_id == raw.id)
    ).all()
    assert len(total_jobs) == 6


# --- 9. Resetting failed email to unparsed and re-running works ---
def test_9_resetting_failed_to_unparsed_and_rerunning_works(
    monkeypatch: pytest.MonkeyPatch, db_session_2b: Session, parser_user: User
) -> None:
    """Resetting a failed email to unparsed allows successful reprocessing."""

    # First run fails
    def mock_fail(self, html_body: str, subject: str | None = None) -> ParseResult:
        raise ValueError("Bug in parser")

    monkeypatch.setattr(LinkedInParser, "parse", mock_fail)

    html, subject, sender = _load_eml_content(LINKEDIN_FIXTURE_PATH)
    raw = RawEmail(
        id=uuid.uuid4(),
        user_id=parser_user.id,
        gmail_message_id="fix_retry_msg",
        source="linkedin",
        subject=subject,
        html_body=html,
        status="unparsed",
    )
    db_session_2b.add(raw)
    db_session_2b.flush()

    stats1 = process_unparsed_emails(db_session_2b, parser_user.id)
    assert stats1["failed"] == 1
    db_session_2b.refresh(raw)
    assert raw.status == "failed"

    # Fix applied (restore real parse method) and reset email to unparsed
    monkeypatch.undo()
    raw.status = "unparsed"
    db_session_2b.commit()

    stats2 = process_unparsed_emails(db_session_2b, parser_user.id)
    assert stats2["parsed"] == 1
    assert stats2["jobs_found"] == 6

    db_session_2b.refresh(raw)
    assert raw.status == "parsed"
    jobs = db_session_2b.scalars(
        select(ParsedJob).where(ParsedJob.raw_email_id == raw.id)
    ).all()
    assert len(jobs) == 6
