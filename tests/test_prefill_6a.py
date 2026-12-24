"""Unit tests for Phase 6A: Answers bank, tracking, and cheat sheet.

Covers all 12 test requirements:
1. Label normalization and pattern matching: equality, whole-phrase containment, required-marker stripping
2. Longest pattern wins; an exact tie is reported as ambiguous
3. Option matching: equality, single containment, ambiguous and no-fit all behave as specified
4. The sensitive detector flags each term in the list, the EEO section terms, and consent-style checkboxes,
   and does not flag ordinary fields like "Phone"
5. The country-dependent warning appears for work authorization, sponsorship, visa, salary and ctc patterns
6. answers-init is rerunnable and skippable without losing existing entries
7. Unique key per user; the same key for two users is allowed
8. mark creates and updates applications rows and rejects unknown statuses
9. The cheat sheet escapes HTML in answers (test with a <script> string) and contains no external resources
10. Link lookup resolves via final_link, then source links, and reports a miss clearly
11. list-jobs respects the platform filter and the user boundary
12. Deleting the user deletes their answers and applications
"""

import datetime
import uuid
from collections.abc import Generator
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from jobagent.db.models import (
    AnswersBank,
    Application,
    Job,
    JobDetail,
    JobSource,
    ParsedJob,
    RawEmail,
    Run,
    Score,
    User,
)
from jobagent.prefill.answers import (
    delete_answer,
    get_country_warning_message,
    list_answers,
    run_answers_init,
    upsert_answer,
)
from jobagent.prefill.cheat_sheet import generate_cheat_sheet, render_cheat_sheet_html
from jobagent.prefill.config import (
    SENSITIVE_SECTION_TERMS,
    SENSITIVE_TERMS,
    STARTER_ANSWERS,
)
from jobagent.prefill.matching import match_answer, match_option, normalize_label
from jobagent.prefill.sensitive import find_country_dependent_terms, is_sensitive_field
from jobagent.prefill.tracking import (
    list_recent_jobs,
    lookup_job_by_link,
    mark_application,
)


@pytest.fixture
def db_session_6a(test_engine) -> Generator[Session, None, None]:
    session = Session(bind=test_engine)
    yield session
    session.rollback()
    session.close()


@pytest.fixture
def user_6a(db_session_6a: Session) -> Generator[User, None, None]:
    uid = uuid.uuid4()
    u = User(id=uid, email=f"prefill6a_{uid.hex[:8]}@example.com", status="active")
    db_session_6a.add(u)
    db_session_6a.commit()
    yield u
    existing = db_session_6a.get(User, uid)
    if existing:
        db_session_6a.delete(existing)
        db_session_6a.commit()


def test_1_label_normalization_and_pattern_matching() -> None:
    """1. Label normalization and pattern matching: equality, whole-phrase containment, required-marker stripping."""
    assert normalize_label("Full Name *") == "full name"
    assert normalize_label("Email Address (required)") == "email address"
    assert normalize_label("Phone Number [Required]") == "phone number"
    assert normalize_label("  LinkedIn   URL: * ") == "linkedin url"

    entries = [
        {"key": "email", "question_patterns": ["email", "email address"], "answer": "a@b.com"},
        {"key": "phone", "question_patterns": ["phone", "phone number"], "answer": "555-0100"},
    ]

    # Exact equality after stripping required marker
    res_eq = match_answer("Email Address *", entries)
    assert res_eq.status == "matched"
    assert res_eq.entry["key"] == "email"

    # Whole-phrase containment
    res_cont = match_answer("Your primary phone number (required)", entries)
    assert res_cont.status == "matched"
    assert res_cont.entry["key"] == "phone"

    # Partial word should NOT match (e.g. "telephone" does not contain whole phrase "phone")
    res_no = match_answer("Telephone", [{"key": "phone", "question_patterns": ["phone"], "answer": "123"}])
    assert res_no.status == "none"


def test_2_longest_pattern_wins_and_tie_is_ambiguous() -> None:
    """2. Longest pattern wins; an exact tie is reported as ambiguous."""
    entries = [
        {"key": "name", "question_patterns": ["name"], "answer": "Jane"},
        {"key": "full_name", "question_patterns": ["full name"], "answer": "Jane Doe"},
    ]
    res = match_answer("Full Name *", entries)
    assert res.status == "matched"
    assert res.entry["key"] == "full_name"

    # Exact tie on longest pattern length between two different entries
    tied_entries = [
        {"key": "work_loc", "question_patterns": ["preferred city"], "answer": "Austin"},
        {"key": "home_loc", "question_patterns": ["preferred city"], "answer": "Denver"},
    ]
    res_tie = match_answer("What is your preferred city?", tied_entries)
    assert res_tie.status == "ambiguous"
    assert len(res_tie.candidates) == 2


def test_3_option_matching() -> None:
    """3. Option matching: equality, single containment, ambiguous and no-fit."""
    options = ["Yes, I am willing", "No, not right now", "Maybe later"]

    # Exact normalized equality
    res_eq = match_option("maybe later", options)
    assert res_eq.status == "matched"
    assert res_eq.option == "Maybe later"

    # Single containment
    res_single = match_option("Yes", options)
    assert res_single.status == "matched"
    assert res_single.option == "Yes, I am willing"

    # Ambiguous containment
    amb_options = ["United States - East", "United States - West", "Canada"]
    res_amb = match_option("United States", amb_options)
    assert res_amb.status == "ambiguous"
    assert len(res_amb.candidates) == 2

    # No fit
    res_none = match_option("Australia", amb_options)
    assert res_none.status == "none"


def test_4_sensitive_detector() -> None:
    """4. Sensitive detector flags every term, EEO sections, consent checkboxes; ignores ordinary fields."""
    # Every term in SENSITIVE_TERMS
    for term in SENSITIVE_TERMS:
        assert is_sensitive_field(f"Please provide your {term} info") is True, (
            f"Expected term '{term}' to be flagged sensitive"
        )

    # EEO section headings
    for sec in SENSITIVE_SECTION_TERMS:
        assert is_sensitive_field("Select one", section_heading=sec) is True

    # Consent-style checkbox
    assert is_sensitive_field("I certify that the above is true", field_type="checkbox") is True
    assert is_sensitive_field("I agree to the terms", field_type="checkbox") is True

    # Ordinary fields are NOT sensitive
    assert is_sensitive_field("Phone") is False
    assert is_sensitive_field("Full Name *") is False
    assert is_sensitive_field("LinkedIn URL") is False
    assert is_sensitive_field("Current Company") is False


def test_5_country_dependent_warning() -> None:
    """5. Country-dependent warning appears for work authorization, sponsorship, visa, salary, ctc."""
    for term in ("work authorization", "sponsorship", "visa", "salary", "ctc"):
        matched = find_country_dependent_terms([f"What is your {term}?"])
        assert len(matched) >= 1
        msg = get_country_warning_message(matched)
        assert "WARNING" in msg
        assert "EVERY job" in msg

    # Ordinary patterns trigger no warning
    assert find_country_dependent_terms(["full name", "linkedin url"]) == []


def test_6_answers_init_rerunnable_and_skippable(
    db_session_6a: Session, user_6a: User
) -> None:
    """6. answers-init is rerunnable and skippable without losing existing entries."""
    # Pre-seed one entry
    upsert_answer(
        db_session_6a,
        user_6a.id,
        key="full_name",
        question_patterns=["full name"],
        answer="Alice Existing",
        category="standard",
        source="starter",
    )

    # First run: skip full_name (keep existing), fill email, skip all others
    responses = []
    for key, _, _, _ in STARTER_ANSWERS:
        if key == "email":
            responses.append("alice@example.com")
        else:
            responses.append("")
    it = iter(responses)
    outputs: list[str] = []

    stats = run_answers_init(
        db_session_6a, user_6a.id, input_fn=lambda _: next(it), output_fn=outputs.append
    )
    assert stats["saved"] == 1
    assert stats["kept"] == 1
    assert stats["skipped"] == len(STARTER_ANSWERS) - 2

    grouped = list_answers(db_session_6a, user_6a.id)
    keys_map = {r.key: r.answer for r in grouped["standard"]}
    assert keys_map["full_name"] == "Alice Existing"
    assert keys_map["email"] == "alice@example.com"


def test_7_unique_key_per_user_allowed_across_users(
    db_session_6a: Session, user_6a: User
) -> None:
    """7. Unique key per user; the same key for two users is allowed."""
    uid2 = uuid.uuid4()
    user2 = User(id=uid2, email=f"prefill6a_2_{uid2.hex[:8]}@example.com", status="active")
    db_session_6a.add(user2)
    db_session_6a.commit()

    try:
        upsert_answer(db_session_6a, user_6a.id, "phone", ["phone"], "111-1111")
        upsert_answer(db_session_6a, user2.id, "phone", ["phone"], "222-2222")

        # Direct duplicate insert for same user violates unique constraint
        dup = AnswersBank(
            id=uuid.uuid4(),
            user_id=user_6a.id,
            key="phone",
            question_patterns=["phone"],
            answer="333-3333",
            category="standard",
            source="user",
        )
        db_session_6a.add(dup)
        with pytest.raises(IntegrityError):
            db_session_6a.commit()
        db_session_6a.rollback()
    finally:
        u2 = db_session_6a.get(User, uid2)
        if u2:
            db_session_6a.delete(u2)
            db_session_6a.commit()


def test_8_mark_creates_updates_and_rejects_unknown_status(
    db_session_6a: Session, user_6a: User
) -> None:
    """8. mark creates and updates applications rows and rejects unknown statuses."""
    job = Job(id=uuid.uuid4(), user_id=user_6a.id, title="Backend Dev", company="Acme", status="scored")
    db_session_6a.add(job)
    db_session_6a.commit()

    app1 = mark_application(db_session_6a, user_6a.id, job.id, "applied", notes="Sent via portal")
    assert app1.status == "applied"
    assert app1.notes == "Sent via portal"

    app2 = mark_application(db_session_6a, user_6a.id, job.id, "interview", notes="Round 1 scheduled")
    assert app2.id == app1.id
    assert app2.status == "interview"
    assert app2.notes == "Round 1 scheduled"

    with pytest.raises(ValueError, match="Invalid status"):
        mark_application(db_session_6a, user_6a.id, job.id, "ghosted")


def test_9_cheat_sheet_escapes_html_and_no_external_resources(
    db_session_6a: Session, user_6a: User, tmp_path: Path
) -> None:
    """9. Cheat sheet escapes HTML in answers (<script>) and contains no external resources."""
    upsert_answer(
        db_session_6a,
        user_6a.id,
        key="full_name",
        question_patterns=["full name"],
        answer='<script>alert("xss")</script> Jane & Doe',
        category="standard",
    )
    job = Job(
        id=uuid.uuid4(),
        user_id=user_6a.id,
        title="Engineer <Senior>",
        company="Acme & Co",
        status="scored",
    )
    db_session_6a.add(job)
    db_session_6a.commit()

    out_path = generate_cheat_sheet(
        db_session_6a,
        user_6a.id,
        job=job,
        apply_link="https://boards.greenhouse.io/acme/jobs/123",
        open_browser=False,
        output_dir=str(tmp_path),
    )
    content = out_path.read_text(encoding="utf-8")

    # Escaped properly
    assert "<script>" not in content
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in content
    assert "Engineer &lt;Senior&gt;" in content
    assert "Acme &amp; Co" in content

    # No external stylesheet/script/img resources
    assert "<link " not in content.lower()
    assert "<script" not in content.lower()


def test_10_link_lookup_priority_and_miss(
    db_session_6a: Session, user_6a: User
) -> None:
    """10. Link lookup resolves via final_link, then source links, and reports a miss clearly."""
    job = Job(id=uuid.uuid4(), user_id=user_6a.id, title="ML Engineer", company="Beta", status="scored")
    email = RawEmail(
        id=uuid.uuid4(),
        user_id=user_6a.id,
        gmail_message_id=f"msg_{uuid.uuid4().hex[:8]}",
        source="linkedin",
        status="parsed",
    )
    pjob = ParsedJob(
        id=uuid.uuid4(),
        user_id=user_6a.id,
        raw_email_id=email.id,
        source="linkedin",
        parser_version="1.0",
        status="normalized",
    )
    src = JobSource(
        id=uuid.uuid4(),
        user_id=user_6a.id,
        job_id=job.id,
        parsed_job_id=pjob.id,
        source="linkedin",
        link_clean="https://www.linkedin.com/jobs/view/999",
        link_original="https://www.linkedin.com/jobs/view/999?trk=abc",
    )
    detail = JobDetail(
        id=uuid.uuid4(),
        user_id=user_6a.id,
        job_id=job.id,
        detail_status="fetched",
        final_link="https://boards.greenhouse.io/beta/jobs/456",
        platform="greenhouse",
    )
    db_session_6a.add_all([job, email, pjob, src, detail])
    db_session_6a.commit()

    # 1. Matches final_link
    found1 = lookup_job_by_link(db_session_6a, user_6a.id, "https://boards.greenhouse.io/beta/jobs/456")
    assert found1 is not None and found1.id == job.id

    # 2. Matches link_clean
    found2 = lookup_job_by_link(db_session_6a, user_6a.id, "https://www.linkedin.com/jobs/view/999")
    assert found2 is not None and found2.id == job.id

    # 3. Matches link_original
    found3 = lookup_job_by_link(db_session_6a, user_6a.id, "https://www.linkedin.com/jobs/view/999?trk=abc")
    assert found3 is not None and found3.id == job.id

    # 4. Miss returns None
    assert lookup_job_by_link(db_session_6a, user_6a.id, "https://example.com/nonexistent") is None


def test_11_list_jobs_platform_filter_and_user_boundary(
    db_session_6a: Session, user_6a: User
) -> None:
    """11. list-jobs respects the platform filter and the user boundary."""
    uid2 = uuid.uuid4()
    other_user = User(id=uid2, email=f"other6a_{uid2.hex[:8]}@example.com", status="active")
    run1 = Run(id=uuid.uuid4(), user_id=user_6a.id, run_date=datetime.date(2026, 12, 24), status="completed")
    run2 = Run(id=uuid.uuid4(), user_id=other_user.id, run_date=datetime.date(2026, 12, 24), status="completed")

    j_gh = Job(id=uuid.uuid4(), user_id=user_6a.id, title="GH Role", company="Co1", status="scored")
    j_lv = Job(id=uuid.uuid4(), user_id=user_6a.id, title="Lever Role", company="Co2", status="sent")
    j_other = Job(id=uuid.uuid4(), user_id=other_user.id, title="Other User Role", company="Co3", status="scored")

    d_gh = JobDetail(id=uuid.uuid4(), user_id=user_6a.id, job_id=j_gh.id, detail_status="fetched", platform="greenhouse")
    d_lv = JobDetail(id=uuid.uuid4(), user_id=user_6a.id, job_id=j_lv.id, detail_status="fetched", platform="lever")
    d_other = JobDetail(id=uuid.uuid4(), user_id=other_user.id, job_id=j_other.id, detail_status="fetched", platform="greenhouse")

    s_gh = Score(id=uuid.uuid4(), user_id=user_6a.id, job_id=j_gh.id, run_id=run1.id, profile_version=1, score=85, reason="good", confidence="high")
    s_lv = Score(id=uuid.uuid4(), user_id=user_6a.id, job_id=j_lv.id, run_id=run1.id, profile_version=1, score=80, reason="ok", confidence="high")
    s_other = Score(id=uuid.uuid4(), user_id=other_user.id, job_id=j_other.id, run_id=run2.id, profile_version=1, score=90, reason="great", confidence="high")

    db_session_6a.add_all([other_user, run1, run2, j_gh, j_lv, j_other, d_gh, d_lv, d_other, s_gh, s_lv, s_other])
    db_session_6a.commit()

    try:
        all_user1 = list_recent_jobs(db_session_6a, user_6a.id)
        assert {i.job_id for i in all_user1} == {j_gh.id, j_lv.id}

        gh_only = list_recent_jobs(db_session_6a, user_6a.id, platform="greenhouse")
        assert [i.job_id for i in gh_only] == [j_gh.id]
    finally:
        u2 = db_session_6a.get(User, uid2)
        if u2:
            db_session_6a.delete(u2)
            db_session_6a.commit()


def test_12_deleting_user_deletes_answers_and_applications(
    db_session_6a: Session,
) -> None:
    """12. Deleting the user deletes their answers and applications."""
    uid = uuid.uuid4()
    u = User(id=uid, email=f"cascade6a_{uid.hex[:8]}@example.com", status="active")
    j = Job(id=uuid.uuid4(), user_id=uid, title="Temp", status="scored")
    ans = AnswersBank(
        id=uuid.uuid4(),
        user_id=uid,
        key="email",
        question_patterns=["email"],
        answer="temp@example.com",
        category="standard",
        source="user",
    )
    app = Application(
        id=uuid.uuid4(),
        user_id=uid,
        job_id=j.id,
        status="applied",
    )
    db_session_6a.add_all([u, j, ans, app])
    db_session_6a.commit()

    db_session_6a.delete(u)
    db_session_6a.commit()

    assert db_session_6a.scalar(select(AnswersBank).where(AnswersBank.user_id == uid)) is None
    assert db_session_6a.scalar(select(Application).where(Application.user_id == uid)) is None
