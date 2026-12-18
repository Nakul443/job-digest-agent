"""Unit and integration tests for Sub-phase 2C: Normalizer + Deduper."""

import datetime
import uuid
from collections.abc import Generator

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from jobagent.db.models import Job, JobSource, ParsedJob, RawEmail, User, UserSettings
from jobagent.normalizer import (
    clean_company_name,
    clean_job_title,
    clean_location_and_work_mode,
    normalize_job,
    process_unnormalized_jobs,
)


@pytest.fixture
def db_session_2c(test_engine: Engine) -> Generator[Session, None, None]:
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
def normalizer_user(db_session_2c: Session) -> User:
    """Create a sample user for normalizer tests."""
    user = User(id=uuid.uuid4(), email=f"norm_{uuid.uuid4().hex[:6]}@example.com")
    settings = UserSettings(user_id=user.id)
    db_session_2c.add_all([user, settings])
    db_session_2c.flush()
    return user


@pytest.fixture
def sample_raw_email(db_session_2c: Session, normalizer_user: User) -> RawEmail:
    """Create a sample raw email to satisfy foreign key constraints."""
    raw = RawEmail(
        id=uuid.uuid4(),
        user_id=normalizer_user.id,
        gmail_message_id=f"msg_{uuid.uuid4().hex[:8]}",
        source="linkedin",
        status="parsed",
    )
    db_session_2c.add(raw)
    db_session_2c.flush()
    return raw


# --- 1. Company normalization ---
def test_1_company_suffix_and_casing_variants_normalize_to_same() -> None:
    """Company suffix and casing variants normalize to the same company name."""
    v1 = clean_company_name("Google India Pvt. Ltd.")
    v2 = clean_company_name("GOOGLE INDIA")
    v3 = clean_company_name("Google India LLC")
    v4 = clean_company_name("Google India, Inc.")
    v5 = clean_company_name("google india corporation")

    assert v1 == "Google India"
    assert v2 == "Google India"
    assert v3 == "Google India"
    assert v4 == "Google India"
    assert v5 == "Google India"


# --- 2. Raw data preservation ---
def test_2_raw_values_remain_unchanged_after_normalizing(
    db_session_2c: Session, normalizer_user: User, sample_raw_email: RawEmail
) -> None:
    """Original raw values remain unchanged after normalizing."""
    pjob = ParsedJob(
        id=uuid.uuid4(),
        user_id=normalizer_user.id,
        raw_email_id=sample_raw_email.id,
        source="linkedin",
        source_job_id="999",
        title_raw="Software Engineer -December Hiring 2026",
        company_raw="Express Analytics Pvt Ltd",
        location_raw="India (Remote)",
        parser_version="linkedin-v1",
        status="parsed",
    )
    db_session_2c.add(pjob)
    db_session_2c.flush()

    process_unnormalized_jobs(db_session_2c, normalizer_user.id)

    db_session_2c.refresh(pjob)
    assert pjob.title_raw == "Software Engineer -December Hiring 2026"
    assert pjob.company_raw == "Express Analytics Pvt Ltd"
    assert pjob.location_raw == "India (Remote)"
    assert pjob.status == "normalized"

    job = db_session_2c.scalar(select(Job).where(Job.user_id == normalizer_user.id))
    assert job is not None
    assert job.title_raw == "Software Engineer -December Hiring 2026"
    assert job.company_raw == "Express Analytics Pvt Ltd"
    assert job.location_raw == "India (Remote)"
    # Cleaned values
    assert job.title == "Software Engineer"
    assert job.company == "Express Analytics"
    assert job.location == "India"
    assert job.work_mode == "remote"


# --- 3. Layer 1 deduplication ---
def test_3_same_source_job_id_produces_one_job_with_source_attached(
    db_session_2c: Session, normalizer_user: User, sample_raw_email: RawEmail
) -> None:
    """Same source job ID across two batches produces one job with multiple sources attached."""
    # Batch 1
    pj1 = ParsedJob(
        id=uuid.uuid4(),
        user_id=normalizer_user.id,
        raw_email_id=sample_raw_email.id,
        source="linkedin",
        source_job_id="job_l1_123",
        title_raw="Backend Dev",
        company_raw="Acme Corp",
        parser_version="linkedin-v1",
        status="parsed",
    )
    db_session_2c.add(pj1)
    db_session_2c.flush()
    process_unnormalized_jobs(db_session_2c, normalizer_user.id)

    # Batch 2 with same source and source_job_id
    pj2 = ParsedJob(
        id=uuid.uuid4(),
        user_id=normalizer_user.id,
        raw_email_id=sample_raw_email.id,
        source="linkedin",
        source_job_id="job_l1_123",
        title_raw="Backend Dev Updated Title",
        company_raw="Acme Corp",
        parser_version="linkedin-v1",
        status="parsed",
    )
    db_session_2c.add(pj2)
    db_session_2c.flush()
    stats = process_unnormalized_jobs(db_session_2c, normalizer_user.id)

    assert stats["layer1_merges"] == 1
    jobs = db_session_2c.scalars(
        select(Job).where(Job.user_id == normalizer_user.id)
    ).all()
    assert len(jobs) == 1

    sources = db_session_2c.scalars(
        select(JobSource).where(JobSource.job_id == jobs[0].id)
    ).all()
    assert len(sources) == 2


# --- 4. Layer 2 deduplication ---
def test_4_same_job_from_two_different_sites_merges_via_normalized_key(
    db_session_2c: Session, normalizer_user: User, sample_raw_email: RawEmail
) -> None:
    """Same job from two different sites produces one job with two job_sources."""
    pj_linkedin = ParsedJob(
        id=uuid.uuid4(),
        user_id=normalizer_user.id,
        raw_email_id=sample_raw_email.id,
        source="linkedin",
        source_job_id="li_555",
        title_raw="Full Stack Developer",
        company_raw="Stripe Inc.",
        location_raw="Bengaluru (Hybrid)",
        parser_version="linkedin-v1",
        status="parsed",
    )
    pj_wellfound = ParsedJob(
        id=uuid.uuid4(),
        user_id=normalizer_user.id,
        raw_email_id=sample_raw_email.id,
        source="wellfound",
        source_job_id="wf_777",
        title_raw="Full Stack Developer",
        company_raw="Stripe",
        location_raw="Bengaluru (Hybrid)",
        parser_version="wellfound-v1",
        status="parsed",
    )
    db_session_2c.add_all([pj_linkedin, pj_wellfound])
    db_session_2c.flush()

    stats = process_unnormalized_jobs(db_session_2c, normalizer_user.id)
    assert stats["layer2_merges"] == 1

    jobs = db_session_2c.scalars(
        select(Job).where(Job.user_id == normalizer_user.id)
    ).all()
    assert len(jobs) == 1

    sources = db_session_2c.scalars(
        select(JobSource).where(JobSource.job_id == jobs[0].id)
    ).all()
    assert len(sources) == 2
    source_names = {s.source for s in sources}
    assert source_names == {"linkedin", "wellfound"}


# --- 5. Layer 3 fuzzy near-match ---
def test_5_fuzzy_near_match_sets_possible_duplicate_and_does_not_merge(
    db_session_2c: Session, normalizer_user: User, sample_raw_email: RawEmail
) -> None:
    """Fuzzy near-match sets possible_duplicate_of and does NOT merge."""
    pj1 = ParsedJob(
        id=uuid.uuid4(),
        user_id=normalizer_user.id,
        raw_email_id=sample_raw_email.id,
        source="linkedin",
        source_job_id="li_fuzz_1",
        title_raw="Senior Machine Learning Engineer",
        company_raw="OpenAI LLC",
        location_raw="San Francisco",
        parser_version="linkedin-v1",
        status="parsed",
    )
    db_session_2c.add(pj1)
    db_session_2c.flush()
    process_unnormalized_jobs(db_session_2c, normalizer_user.id)

    # Similar title at same company
    pj2 = ParsedJob(
        id=uuid.uuid4(),
        user_id=normalizer_user.id,
        raw_email_id=sample_raw_email.id,
        source="wellfound",
        source_job_id="wf_fuzz_2",
        title_raw="Sr. Machine Learning Engineer",
        company_raw="OpenAI",
        location_raw="San Francisco",
        parser_version="wellfound-v1",
        status="parsed",
    )
    db_session_2c.add(pj2)
    db_session_2c.flush()
    stats = process_unnormalized_jobs(db_session_2c, normalizer_user.id)

    assert stats["fuzzy_flagged"] == 1
    jobs = db_session_2c.scalars(
        select(Job)
        .where(Job.user_id == normalizer_user.id)
        .order_by(Job.created_at.asc())
    ).all()
    assert len(jobs) == 2  # Kept both, NOT merged!

    job1, job2 = jobs[0], jobs[1]
    assert job1.possible_duplicate_of is None
    assert job2.possible_duplicate_of == job1.id


# --- 6. Repost handling ---
def test_6_repost_handling_within_and_beyond_30_days(
    db_session_2c: Session, normalizer_user: User, sample_raw_email: RawEmail
) -> None:
    """Job sent 10 days ago is not re-queued; job sent 40 days ago is marked reposted."""
    now = datetime.datetime.now(datetime.timezone.utc)

    # Job 1: sent 10 days ago
    sent_recent_job = Job(
        id=uuid.uuid4(),
        user_id=normalizer_user.id,
        status="sent",
        title="Frontend Engineer",
        company="Uber",
        location="Amsterdam",
        normalized_key="uber::frontend engineer::amsterdam",
        last_sent_at=now - datetime.timedelta(days=10),
    )
    # Job 2: sent 40 days ago
    sent_old_job = Job(
        id=uuid.uuid4(),
        user_id=normalizer_user.id,
        status="sent",
        title="Data Analyst",
        company="Uber",
        location="Amsterdam",
        normalized_key="uber::data analyst::amsterdam",
        last_sent_at=now - datetime.timedelta(days=40),
    )
    db_session_2c.add_all([sent_recent_job, sent_old_job])
    db_session_2c.flush()

    # Re-appear in parsed_jobs
    p1 = ParsedJob(
        id=uuid.uuid4(),
        user_id=normalizer_user.id,
        raw_email_id=sample_raw_email.id,
        source="linkedin",
        title_raw="Frontend Engineer",
        company_raw="Uber",
        location_raw="Amsterdam",
        parser_version="linkedin-v1",
        status="parsed",
    )
    p2 = ParsedJob(
        id=uuid.uuid4(),
        user_id=normalizer_user.id,
        raw_email_id=sample_raw_email.id,
        source="linkedin",
        title_raw="Data Analyst",
        company_raw="Uber",
        location_raw="Amsterdam",
        parser_version="linkedin-v1",
        status="parsed",
    )
    db_session_2c.add_all([p1, p2])
    db_session_2c.flush()

    stats = process_unnormalized_jobs(db_session_2c, normalizer_user.id)
    assert stats["reposts"] == 1

    db_session_2c.refresh(sent_recent_job)
    db_session_2c.refresh(sent_old_job)

    # 10 days ago: kept sent, not re-queued
    assert sent_recent_job.status == "sent"
    assert sent_recent_job.is_reposted is False

    # 40 days ago: marked reposted and re-queued as normalized
    assert sent_old_job.status == "normalized"
    assert sent_old_job.is_reposted is True


# --- 7. Incomplete parsed jobs ---
def test_7_incomplete_parsed_jobs_are_kept_with_nulls(
    db_session_2c: Session, normalizer_user: User, sample_raw_email: RawEmail
) -> None:
    """Incomplete parsed jobs are still normalized and kept with null fields."""
    pj = ParsedJob(
        id=uuid.uuid4(),
        user_id=normalizer_user.id,
        raw_email_id=sample_raw_email.id,
        source="linkedin",
        source_job_id="incomplete_1",
        title_raw=None,  # Missing title
        company_raw="Meta",
        location_raw=None,
        is_incomplete=True,
        parser_version="linkedin-v1",
        status="parsed",
    )
    db_session_2c.add(pj)
    db_session_2c.flush()

    stats = process_unnormalized_jobs(db_session_2c, normalizer_user.id)
    assert stats["unique_jobs_out"] == 1

    job = db_session_2c.scalar(select(Job).where(Job.user_id == normalizer_user.id))
    assert job is not None
    assert job.title is None
    assert job.company == "Meta"
    assert job.location is None


# --- 8. Idempotency ---
def test_8_running_normalizer_twice_does_not_create_duplicate_jobs(
    db_session_2c: Session, normalizer_user: User, sample_raw_email: RawEmail
) -> None:
    """Running normalizer twice does not create duplicate jobs."""
    pj = ParsedJob(
        id=uuid.uuid4(),
        user_id=normalizer_user.id,
        raw_email_id=sample_raw_email.id,
        source="linkedin",
        source_job_id="idemp_1",
        title_raw="DevOps Engineer",
        company_raw="Netflix",
        location_raw="Remote",
        parser_version="linkedin-v1",
        status="parsed",
    )
    db_session_2c.add(pj)
    db_session_2c.flush()

    stats1 = process_unnormalized_jobs(db_session_2c, normalizer_user.id)
    assert stats1["unique_jobs_out"] == 1

    # Second run without new parsed jobs
    stats2 = process_unnormalized_jobs(db_session_2c, normalizer_user.id)
    assert stats2["parsed_in"] == 0
    assert stats2["unique_jobs_out"] == 0

    total_jobs = db_session_2c.scalars(
        select(Job).where(Job.user_id == normalizer_user.id)
    ).all()
    assert len(total_jobs) == 1


# --- 9. Cross-run deduplication ---
def test_9_dedupe_works_against_existing_jobs_from_earlier_runs(
    db_session_2c: Session, normalizer_user: User, sample_raw_email: RawEmail
) -> None:
    """Dedupe works against existing jobs from earlier runs, not just the current batch."""
    # Pre-existing job from last week
    old_job = Job(
        id=uuid.uuid4(),
        user_id=normalizer_user.id,
        status="detailed",
        title="Product Manager",
        company="Apple",
        location="Cupertino",
        normalized_key="apple::product manager::cupertino",
        first_seen_at=datetime.datetime.now(datetime.timezone.utc)
        - datetime.timedelta(days=7),
    )
    db_session_2c.add(old_job)
    db_session_2c.flush()

    # Today's batch has the same job
    new_pj = ParsedJob(
        id=uuid.uuid4(),
        user_id=normalizer_user.id,
        raw_email_id=sample_raw_email.id,
        source="linkedin",
        title_raw="Product Manager",
        company_raw="Apple Inc",
        location_raw="Cupertino",
        parser_version="linkedin-v1",
        status="parsed",
    )
    db_session_2c.add(new_pj)
    db_session_2c.flush()

    stats = process_unnormalized_jobs(db_session_2c, normalizer_user.id)
    assert stats["layer2_merges"] == 1

    all_jobs = db_session_2c.scalars(
        select(Job).where(Job.user_id == normalizer_user.id)
    ).all()
    assert len(all_jobs) == 1
    assert all_jobs[0].id == old_job.id


# --- 10. Cascade delete ---
def test_10_deleting_user_deletes_jobs_and_sources(
    db_session_2c: Session, sample_raw_email: RawEmail
) -> None:
    """Deleting a user removes their jobs and job_sources."""
    user = User(id=uuid.uuid4(), email="cascade_user_2c@example.com")
    db_session_2c.add(user)
    db_session_2c.flush()

    job = Job(
        id=uuid.uuid4(),
        user_id=user.id,
        status="normalized",
        title="Security Engineer",
        company="Cloudflare",
    )
    db_session_2c.add(job)
    db_session_2c.flush()

    pj = ParsedJob(
        id=uuid.uuid4(),
        user_id=user.id,
        raw_email_id=sample_raw_email.id,
        source="linkedin",
        parser_version="linkedin-v1",
        status="normalized",
    )
    db_session_2c.add(pj)
    db_session_2c.flush()

    source = JobSource(
        id=uuid.uuid4(),
        user_id=user.id,
        job_id=job.id,
        parsed_job_id=pj.id,
        source="linkedin",
    )
    db_session_2c.add(source)
    db_session_2c.flush()

    # Delete user
    db_session_2c.delete(user)
    db_session_2c.flush()

    assert db_session_2c.scalar(select(Job).where(Job.user_id == user.id)) is None
    assert (
        db_session_2c.scalar(select(JobSource).where(JobSource.user_id == user.id))
        is None
    )
