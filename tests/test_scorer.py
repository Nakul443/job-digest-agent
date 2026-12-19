"""Unit and integration tests for Sub-phase 3B: Rule-based Scorer."""

import datetime
import uuid
from collections.abc import Generator

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from jobagent.db.models import (
    FilteredOut,
    Job,
    JobSource,
    Profile,
    RawEmail,
    Score,
    User,
    UserSettings,
)
from jobagent.profile import save_user_profile
from jobagent.scorer import (
    LIMITED_INFO_MAX_SCORE,
    SCORE_FLOOR,
    evaluate_job,
    process_unscored_jobs,
)


@pytest.fixture
def db_session_3b(test_engine: Engine) -> Generator[Session, None, None]:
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
def scorer_user(db_session_3b: Session) -> User:
    """Create a sample user for scorer tests."""
    user = User(id=uuid.uuid4(), email=f"scorer_{uuid.uuid4().hex[:6]}@example.com")
    settings = UserSettings(user_id=user.id)
    db_session_3b.add_all([user, settings])
    db_session_3b.flush()
    return user


@pytest.fixture
def standard_profile(db_session_3b: Session, scorer_user: User) -> Profile:
    """Create a standard test profile."""
    data = {
        "skills": [
            {"name": "Python", "aliases": ["py", "python3"]},
            {"name": "FastAPI", "aliases": ["fast-api"]},
            {"name": "PostgreSQL", "aliases": ["postgres", "psql"]},
            {"name": "Java", "aliases": []},
            {"name": "C++", "aliases": ["cpp"]},
            {"name": "Node.js", "aliases": ["nodejs"]},
        ],
        "target_title_terms": [
            "Backend Engineer",
            "Software Engineer",
            "Python Developer",
        ],
        "excluded_title_terms": ["Manager", "Director", "Sales"],
        "experience_min_years": 1,
        "experience_max_years": 4,
        "home_location_terms": ["India", "Bengaluru", "Bangalore", "Delhi"],
        "needs_sponsorship_abroad": True,
    }
    prof, _ = save_user_profile(db_session_3b, scorer_user.id, data)
    return prof


# --- 1. Whole-word matching & aliases ---
def test_1_whole_word_matching_and_aliases(standard_profile: Profile) -> None:
    """'Java' does not match 'JavaScript'; aliases match properly."""
    # Java should NOT match inside JavaScript
    job_js = Job(
        title="Frontend Engineer",
        location="Bengaluru",
        extras={"snippet": "Required skills: JavaScript and React"},
    )
    res_js = evaluate_job(job_js, standard_profile)
    assert "Java" not in res_js.matched_skills

    # Alias 'py' matches Python
    job_py = Job(
        title="Developer",
        location="Bengaluru",
        extras={"snippet": "Looking for py backend talent"},
    )
    res_py = evaluate_job(job_py, standard_profile)
    assert "Python" in res_py.matched_skills


# --- 2. Skills with symbols ---
def test_2_skills_with_symbols_match_accurately(standard_profile: Profile) -> None:
    """Skills with symbols like 'C++' and 'Node.js' match correctly."""
    job_sym = Job(
        title="Systems Developer",
        location="Bengaluru",
        extras={"snippet": "Experience with C++ and Node.js required"},
    )
    res = evaluate_job(job_sym, standard_profile)
    assert "C++" in res.matched_skills
    assert "Node.js" in res.matched_skills


# --- 3. Excluded title term ---
def test_3_excluded_title_term_rejects(standard_profile: Profile) -> None:
    """Excluded title term rejects with the right reason."""
    job = Job(
        title="Engineering Manager - Backend",
        location="Bengaluru",
        extras={"snippet": "Leading a team of Python engineers"},
    )
    res = evaluate_job(job, standard_profile)
    assert res.action == "filter"
    assert res.rule == "excluded_title_term"
    assert "Manager" in res.reason


# --- 4. Experience too high vs within range ---
def test_4_experience_too_high_and_within_range(standard_profile: Profile) -> None:
    """Years above user's max are rejected; years within range pass."""
    # Above max (max is 4, job wants 5+)
    job_high = Job(
        title="Backend Engineer",
        location="Bengaluru",
        extras={"snippet": "Must have 5+ years of experience with Python"},
    )
    res_high = evaluate_job(job_high, standard_profile)
    assert res_high.action == "filter"
    assert res_high.rule == "experience_too_high"

    # Within range (wants 2-4 years)
    job_ok = Job(
        title="Backend Engineer",
        location="Bengaluru",
        extras={"snippet": "Requires 2-4 years of hands-on experience"},
    )
    res_ok = evaluate_job(job_ok, standard_profile)
    assert res_ok.action == "score"
    assert res_ok.experience_required is not None


# --- 5. Multiple different year numbers produce experience_unclear ---
def test_5_multiple_year_numbers_produce_experience_unclear(
    standard_profile: Profile,
) -> None:
    """Multiple different year numbers produce experience_unclear and no rejection."""
    job_multi = Job(
        title="Backend Engineer",
        location="Bengaluru",
        extras={
            "snippet": "Need 3 years in Python, 5 years in AWS, and 8 years in tech overall"
        },
    )
    res = evaluate_job(job_multi, standard_profile)
    assert res.action == "score"
    assert "experience_unclear" in res.flags


# --- 6. No years found passes with experience_required null ---
def test_6_no_years_found_passes_with_null_experience(
    standard_profile: Profile,
) -> None:
    """No years found: job passes, experience_required is null."""
    job_no_yrs = Job(
        title="Backend Engineer",
        location="Bengaluru",
        extras={"snippet": "Looking for energetic Python builders"},
    )
    res = evaluate_job(job_no_yrs, standard_profile)
    assert res.action == "score"
    assert res.experience_required is None


# --- 7. Outside-home with explicit no-sponsorship rejected ---
def test_7_outside_home_with_no_sponsorship_rejected(standard_profile: Profile) -> None:
    """Outside-home job with explicit no-sponsorship wording is rejected."""
    job = Job(
        title="Backend Engineer",
        location="Berlin, Germany",
        extras={
            "snippet": "Python role. Note: we are unable to sponsor visas for this position."
        },
    )
    res = evaluate_job(job, standard_profile)
    assert res.action == "filter"
    assert res.rule == "no_sponsorship_outside_home"
    assert "outside_home_location" in res.flags


# --- 8. Outside-home without sponsorship wording kept ---
def test_8_outside_home_without_sponsorship_kept_with_flag(
    standard_profile: Profile,
) -> None:
    """Outside-home job without sponsorship wording is kept with sponsorship_unknown, no penalty."""
    job = Job(
        title="Backend Engineer",
        location="London, UK",
        extras={"snippet": "Great Python and FastAPI opportunity in London."},
    )
    res = evaluate_job(job, standard_profile)
    assert res.action == "score"
    assert "sponsorship_unknown" in res.flags
    assert "outside_home_location" in res.flags
    assert res.sponsorship == "unknown"


# --- 9. Job with empty or unclear location not treated as outside home ---
def test_9_empty_location_not_outside_home(standard_profile: Profile) -> None:
    """Job with empty or unclear location is not treated as outside home."""
    job_empty = Job(
        title="Backend Engineer",
        location=None,
        extras={"snippet": "Python backend role."},
    )
    res = evaluate_job(job_empty, standard_profile)
    assert "outside_home_location" not in res.flags
    assert "sponsorship_unknown" not in res.flags


# --- 10. No skill or title overlap is rejected ---
def test_10_no_skill_or_title_overlap_rejected(standard_profile: Profile) -> None:
    """No skill or title-term overlap is rejected."""
    job_unrelated = Job(
        title="Chef de Cuisine",
        location="Bengaluru",
        extras={"snippet": "Expertise in French culinary arts and pastry"},
    )
    res = evaluate_job(job_unrelated, standard_profile)
    assert res.action == "filter"
    assert res.rule == "no_overlap"


# --- 11. Limited info job capped at 60 and flagged ---
def test_11_limited_info_capped_and_flagged(standard_profile: Profile) -> None:
    """Limited-info job (no extras) is capped at 60 and flagged."""
    # Title matches (+30), experience not stated (+10) -> score 40, capped at 60
    job_limited = Job(
        title="Backend Engineer",
        location="Bengaluru",
        extras=None,  # No extras
    )
    res = evaluate_job(job_limited, standard_profile)
    assert res.action == "score"
    assert "limited_info" in res.flags
    assert res.confidence == "low"
    assert res.score <= LIMITED_INFO_MAX_SCORE


# --- 12. Score below floor goes to filtered_out ---
def test_12_score_below_floor_filtered(
    db_session_3b: Session, scorer_user: User, standard_profile: Profile
) -> None:
    """Score below floor goes to filtered_out with rule below_floor."""
    # Only 1 skill matches (+10), title does not match (0), exp not stated (+10) -> score 20 (< 30)
    job_low = Job(
        id=uuid.uuid4(),
        user_id=scorer_user.id,
        status="normalized",
        title="DevOps Specialist",
        location="Bengaluru",
        extras={"snippet": "Occasional scripts in Python"},
    )
    db_session_3b.add(job_low)
    db_session_3b.flush()

    stats = process_unscored_jobs(db_session_3b, scorer_user.id)
    assert stats["below_floor"] == 1

    db_session_3b.refresh(job_low)
    assert job_low.status == "filtered"

    filtered_row = db_session_3b.scalar(
        select(FilteredOut).where(FilteredOut.job_id == job_low.id)
    )
    assert filtered_row is not None
    assert filtered_row.rule == "below_floor"


# --- 13. Idempotency: scoring twice does not duplicate rows ---
def test_13_scoring_twice_is_idempotent(
    db_session_3b: Session, scorer_user: User, standard_profile: Profile
) -> None:
    """Scoring twice does not create duplicate rows."""
    job = Job(
        id=uuid.uuid4(),
        user_id=scorer_user.id,
        status="normalized",
        title="Python Developer",
        location="Bengaluru",
        extras={"snippet": "FastAPI and PostgreSQL"},
    )
    db_session_3b.add(job)
    db_session_3b.flush()

    stats1 = process_unscored_jobs(db_session_3b, scorer_user.id)
    assert stats1["scored"] == 1

    # Simulate re-running where job status is normalized or rescore is triggered
    job.status = "normalized"
    db_session_3b.commit()

    stats2 = process_unscored_jobs(db_session_3b, scorer_user.id)
    assert stats2["scored"] == 0
    assert stats2["skipped_already_evaluated"] == 1

    scores = db_session_3b.scalars(select(Score).where(Score.job_id == job.id)).all()
    assert len(scores) == 1


# --- 14. Profile bump + rescore re-evaluates unsent jobs only ---
def test_14_rescore_reevaluates_unsent_jobs_only(
    db_session_3b: Session, scorer_user: User, standard_profile: Profile
) -> None:
    """Profile version bump plus rescore re-evaluates unsent jobs only, never sent ones."""
    now = datetime.datetime.now(datetime.UTC)
    # Unsent job (was scored under v1)
    unsent_job = Job(
        id=uuid.uuid4(),
        user_id=scorer_user.id,
        status="scored",
        title="Backend Engineer",
        location="Bengaluru",
        extras={"snippet": "Python, FastAPI"},
        created_at=now - datetime.timedelta(days=2),
    )
    # Sent job (must never be touched)
    sent_job = Job(
        id=uuid.uuid4(),
        user_id=scorer_user.id,
        status="sent",
        title="Backend Engineer",
        location="Bengaluru",
        extras={"snippet": "Python, FastAPI"},
        last_sent_at=now - datetime.timedelta(days=2),
        created_at=now - datetime.timedelta(days=2),
    )
    db_session_3b.add_all([unsent_job, sent_job])
    db_session_3b.flush()

    # Update profile to version 2 with Go added
    new_data = {
        "skills": [{"name": "Python", "aliases": []}, {"name": "Go", "aliases": []}],
        "target_title_terms": ["Backend Engineer"],
        "experience_min_years": 1,
        "experience_max_years": 4,
    }
    prof_v2, _ = save_user_profile(db_session_3b, scorer_user.id, new_data)
    assert prof_v2.version == 2

    # Run rescore for last 7 days
    stats = process_unscored_jobs(db_session_3b, scorer_user.id, rescore_days=7)
    assert stats["scored"] == 1  # unsent_job rescored

    # Verify score exists for version 2 on unsent_job
    score_v2 = db_session_3b.scalar(
        select(Score).where(Score.job_id == unsent_job.id, Score.profile_version == 2)
    )
    assert score_v2 is not None

    # Sent job was NOT scored for version 2
    sent_score_v2 = db_session_3b.scalar(
        select(Score).where(Score.job_id == sent_job.id, Score.profile_version == 2)
    )
    assert sent_score_v2 is None
    db_session_3b.refresh(sent_job)
    assert sent_job.status == "sent"


# --- 15. Refuses to run with no current profile ---
def test_15_refuses_to_run_with_no_profile(db_session_3b: Session) -> None:
    """Refuses to run when user has no current profile."""
    user_no_prof = User(id=uuid.uuid4(), email="noprof@example.com")
    db_session_3b.add(user_no_prof)
    db_session_3b.flush()

    with pytest.raises(ValueError) as exc:
        process_unscored_jobs(db_session_3b, user_no_prof.id)

    assert "No current active profile found" in str(exc.value)


# --- 16. Flags reposted and possible_duplicate appear ---
def test_16_flags_reposted_and_possible_duplicate_appear(
    standard_profile: Profile,
) -> None:
    """Flags reposted and possible_duplicate appear when job fields dictate."""
    job_reposted = Job(
        title="Backend Engineer",
        location="Bengaluru",
        is_reposted=True,
        possible_duplicate_of=uuid.uuid4(),
        extras={"snippet": "Python role"},
    )
    res = evaluate_job(job_reposted, standard_profile)
    assert "reposted" in res.flags
    assert "possible_duplicate" in res.flags
