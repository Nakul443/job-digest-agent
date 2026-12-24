"""Unit and integration tests for Sub-phase 3C: Excel Builder."""

import datetime
import uuid
from collections.abc import Generator
from pathlib import Path

import openpyxl
import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from jobagent.db.models import (
    Digest,
    FilteredOut,
    Job,
    JobSource,
    ParsedJob,
    RawEmail,
    Run,
    Score,
    User,
    UserSettings,
)
from jobagent.excel import (
    FilteredRowData,
    JobRowData,
    build_daily_digest,
    build_digest_workbook,
    cleanup_old_digests,
    pick_best_and_other_links,
)


@pytest.fixture
def db_session_3c(test_engine: Engine) -> Generator[Session, None, None]:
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
def excel_user(db_session_3c: Session) -> User:
    """Create a sample user for excel tests."""
    user = User(id=uuid.uuid4(), email=f"excel_{uuid.uuid4().hex[:6]}@example.com")
    settings = UserSettings(user_id=user.id)
    db_session_3c.add_all([user, settings])
    db_session_3c.flush()
    return user


# --- 1. Workbook has the three tabs with the exact column order ---
def test_1_workbook_has_three_tabs_and_exact_column_order() -> None:
    """Workbook has Today's Jobs, Filtered Out, Run Summary with exact columns."""
    wb = build_digest_workbook([], [], {"Run Date": "2026-12-19"})
    assert wb.sheetnames == ["Today's Jobs", "Filtered Out", "Run Summary"]

    ws_jobs = wb["Today's Jobs"]
    job_headers = [cell.value for cell in ws_jobs[1]]
    expected_job_headers = [
        "Score",
        "Title",
        "Company",
        "Why it fits",
        "Apply link",
        "Location",
        "Work mode",
        "Matched skills",
        "Missing skills",
        "Experience required",
        "Sponsorship",
        "Flags",
        "Seen on",
        "Platform",
        "Other links",
        "Application status",
    ]
    assert job_headers == expected_job_headers

    ws_filt = wb["Filtered Out"]
    filt_headers = [cell.value for cell in ws_filt[1]]
    expected_filt_headers = [
        "Title",
        "Company",
        "Location",
        "Rule",
        "Reason",
        "Seen on",
        "Link",
    ]
    assert filt_headers == expected_filt_headers


# --- 2. Rows are sorted by score, ties stable ---
def test_2_rows_sorted_by_score_with_stable_ties() -> None:
    """Rows are sorted by score desc, then company asc, title asc."""
    jobs = [
        JobRowData(
            score=50,
            title="B Title",
            company="Beta Corp",
            why_it_fits="",
            apply_link=None,
            location=None,
            work_mode=None,
            matched_skills=[],
            experience_required=None,
            sponsorship=None,
            flags=[],
            seen_on=[],
            other_links=None,
        ),
        JobRowData(
            score=90,
            title="Z Title",
            company="Omega Inc",
            why_it_fits="",
            apply_link=None,
            location=None,
            work_mode=None,
            matched_skills=[],
            experience_required=None,
            sponsorship=None,
            flags=[],
            seen_on=[],
            other_links=None,
        ),
        JobRowData(
            score=50,
            title="A Title",
            company="Alpha Corp",
            why_it_fits="",
            apply_link=None,
            location=None,
            work_mode=None,
            matched_skills=[],
            experience_required=None,
            sponsorship=None,
            flags=[],
            seen_on=[],
            other_links=None,
        ),
        JobRowData(
            score=50,
            title="B Title",
            company="Alpha Corp",
            why_it_fits="",
            apply_link=None,
            location=None,
            work_mode=None,
            matched_skills=[],
            experience_required=None,
            sponsorship=None,
            flags=[],
            seen_on=[],
            other_links=None,
        ),
    ]
    wb = build_digest_workbook(jobs, [], {})
    ws = wb["Today's Jobs"]

    # Row 2 should be score 90 (Omega Inc)
    assert ws.cell(row=2, column=1).value == 90
    assert ws.cell(row=2, column=3).value == "Omega Inc"

    # Row 3 should be score 50 (Alpha Corp, A Title)
    assert ws.cell(row=3, column=1).value == 50
    assert ws.cell(row=3, column=3).value == "Alpha Corp"
    assert ws.cell(row=3, column=2).value == "A Title"

    # Row 4 should be score 50 (Alpha Corp, B Title)
    assert ws.cell(row=4, column=1).value == 50
    assert ws.cell(row=4, column=3).value == "Alpha Corp"
    assert ws.cell(row=4, column=2).value == "B Title"

    # Row 5 should be score 50 (Beta Corp, B Title)
    assert ws.cell(row=5, column=1).value == 50
    assert ws.cell(row=5, column=3).value == "Beta Corp"


# --- 3. 205 jobs produce 200 rows and the summary records 5 cut ---
def test_3_jobs_capped_at_200_and_summary_records_cut() -> None:
    """Over 200 jobs show top 200 and summary records cut count."""
    jobs = [
        JobRowData(
            score=i,
            title=f"Job {i}",
            company="Acme",
            why_it_fits="",
            apply_link=None,
            location=None,
            work_mode=None,
            matched_skills=[],
            experience_required=None,
            sponsorship=None,
            flags=[],
            seen_on=[],
            other_links=None,
        )
        for i in range(205)
    ]
    summary = {"Rows in Main Tab": 200, "Rows Cut by 200 Cap": 5}
    wb = build_digest_workbook(jobs, [], summary)
    ws_jobs = wb["Today's Jobs"]
    # 1 header row + 200 job rows = 201 rows total
    assert ws_jobs.max_row == 201

    ws_sum = wb["Run Summary"]
    summary_dict = {
        ws_sum.cell(row=r, column=1).value: ws_sum.cell(row=r, column=2).value
        for r in range(2, ws_sum.max_row + 1)
    }
    assert summary_dict["Rows Cut by 200 Cap"] == "5"


# --- 4. Zero jobs still produces a valid workbook ---
def test_4_zero_jobs_produces_valid_workbook() -> None:
    """Zero jobs builds a valid workbook with headers and summary."""
    wb = build_digest_workbook([], [], {"Jobs Found": 0})
    assert wb["Today's Jobs"].max_row == 1
    assert wb["Filtered Out"].max_row == 1
    assert wb["Run Summary"].max_row >= 2


# --- 5. A title starting with = is stored as text, not a formula ---
def test_5_formula_injection_guard() -> None:
    """Formula characters (=, +, -, @) are sanitized as text."""
    jobs = [
        JobRowData(
            score=80,
            title="=1+1",
            company="+EvilCorp",
            why_it_fits="@Formula",
            apply_link=None,
            location="-Remote",
            work_mode=None,
            matched_skills=[],
            experience_required=None,
            sponsorship=None,
            flags=[],
            seen_on=[],
            other_links=None,
        )
    ]
    wb = build_digest_workbook(jobs, [], {})
    ws = wb["Today's Jobs"]

    # Values should be prepended with quote and safe
    assert str(ws.cell(row=2, column=2).value).startswith("'=")
    assert str(ws.cell(row=2, column=3).value).startswith("'+")
    assert str(ws.cell(row=2, column=4).value).startswith("'@")
    assert str(ws.cell(row=2, column=6).value).startswith("'-")


# --- 6. Apply link follows source priority order ---
def test_6_apply_link_source_priority() -> None:
    """Link priority: wellfound > instahyre > indeed > naukri > linkedin."""
    sources = [
        {"source": "linkedin", "link_clean": "https://linkedin.com/job1"},
        {"source": "wellfound", "link_clean": "https://wellfound.com/job1"},
        {"source": "indeed", "link_clean": "https://indeed.com/job1"},
    ]
    apply_link, other_links = pick_best_and_other_links(sources)
    assert apply_link == "https://wellfound.com/job1"
    assert "indeed" in (other_links or "")
    assert "linkedin" in (other_links or "")


# --- 7. Missing fields appear blank ---
def test_7_missing_fields_appear_blank() -> None:
    """Missing fields appear as blank, never as None string."""
    jobs = [
        JobRowData(
            score=75,
            title=None,
            company=None,
            why_it_fits="",
            apply_link=None,
            location=None,
            work_mode=None,
            matched_skills=[],
            experience_required=None,
            sponsorship=None,
            flags=[],
            seen_on=[],
            other_links=None,
        )
    ]
    wb = build_digest_workbook(jobs, [], {})
    ws = wb["Today's Jobs"]
    # Check Title (column 2), Company (column 3), Location (column 6)
    assert ws.cell(row=2, column=2).value == ""
    assert ws.cell(row=2, column=3).value == ""
    assert ws.cell(row=2, column=6).value == ""


# --- 8. Rebuild overwrites a built digest, refuses a sent one ---
def test_8_rebuild_overwrites_built_refuses_sent(
    db_session_3c: Session, excel_user: User
) -> None:
    """Rebuilding for the same run updates a built digest, raises error if sent."""
    run = Run(
        id=uuid.uuid4(),
        user_id=excel_user.id,
        run_date=datetime.date(2026, 12, 19),
        status="completed",
    )
    db_session_3c.add(run)
    db_session_3c.flush()

    # Build 1
    d1 = build_daily_digest(db_session_3c, excel_user.id, run_id=run.id)
    assert d1.status == "built"

    # Build 2 (overwrite)
    d2 = build_daily_digest(db_session_3c, excel_user.id, run_id=run.id)
    assert d2.id == d1.id
    assert d2.status == "built"

    # Mark as sent
    d2.status = "sent"
    db_session_3c.commit()

    # Build 3 should refuse
    with pytest.raises(ValueError) as exc:
        build_daily_digest(db_session_3c, excel_user.id, run_id=run.id)
    assert "already been sent" in str(exc.value)


# --- 9. Old files cleanup ---
def test_9_cleanup_old_digests(tmp_path: Path) -> None:
    """Cleanup deletes digest files older than 30 days, leaving others untouched."""
    now = datetime.datetime.now(datetime.UTC)
    old_file = tmp_path / "digest_2026-10-01.xlsx"
    new_file = tmp_path / "digest_2026-12-19.xlsx"
    other_file = tmp_path / "notes.txt"

    old_file.write_text("old")
    new_file.write_text("new")
    other_file.write_text("keep")

    # Set old mtime (40 days ago)
    old_time = (now - datetime.timedelta(days=40)).timestamp()
    import os

    os.utime(old_file, (old_time, old_time))

    deleted = cleanup_old_digests(tmp_path, retention_days=30)
    assert deleted == 1
    assert not old_file.exists()
    assert new_file.exists()
    assert other_file.exists()


# --- 10. Deleting the user deletes their digests rows ---
def test_10_deleting_user_cascades_to_digests(db_session_3c: Session) -> None:
    """Deleting user removes all digest records."""
    user = User(id=uuid.uuid4(), email="cascade_digest@example.com")
    db_session_3c.add(user)
    db_session_3c.flush()

    run = Run(
        id=uuid.uuid4(),
        user_id=user.id,
        run_date=datetime.date(2026, 12, 19),
        status="completed",
    )
    db_session_3c.add(run)
    db_session_3c.flush()

    digest = Digest(
        id=uuid.uuid4(),
        user_id=user.id,
        run_id=run.id,
        file_path="/tmp/test.xlsx",
        job_count=0,
        filtered_count=0,
        status="built",
    )
    db_session_3c.add(digest)
    db_session_3c.flush()

    db_session_3c.delete(user)
    db_session_3c.flush()

    assert db_session_3c.scalar(select(Digest).where(Digest.user_id == user.id)) is None
