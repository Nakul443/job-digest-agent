"""Unit tests for Sub-phase 3A: Minimal profile loading and versioning."""

import json
import uuid
from collections.abc import Generator

import pytest
from pydantic import ValidationError
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from jobagent.db.models import Profile, User, UserSettings
from jobagent.profile import (
    get_current_profile,
    load_profile_from_file,
    save_user_profile,
)


@pytest.fixture
def db_session_3a(test_engine: Engine) -> Generator[Session, None, None]:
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
def profile_user(db_session_3a: Session) -> User:
    """Create a sample user for profile tests."""
    user = User(
        id=uuid.uuid4(), email=f"profile_user_{uuid.uuid4().hex[:6]}@example.com"
    )
    settings = UserSettings(user_id=user.id)
    db_session_3a.add_all([user, settings])
    db_session_3a.flush()
    return user


def test_1_first_profile_becomes_v1_and_current(
    db_session_3a: Session, profile_user: User
) -> None:
    """1. Loading creates version 1 and marks it current."""
    data = {
        "skills": [
            {"name": "Python", "aliases": ["py"]},
            {"name": "FastAPI", "aliases": []},
        ],
        "target_title_terms": ["Backend Engineer", "Software Engineer"],
        "excluded_title_terms": ["Manager"],
        "experience_min_years": 1,
        "experience_max_years": 4,
        "home_location_terms": ["India", "Remote"],
        "needs_sponsorship_abroad": True,
    }
    p1, created = save_user_profile(db_session_3a, profile_user.id, data)

    assert created is True
    assert p1.version == 1
    assert p1.is_current is True
    assert len(p1.skills) == 2
    assert p1.experience_min_years == 1
    assert p1.experience_max_years == 4

    current = get_current_profile(db_session_3a, profile_user.id)
    assert current is not None
    assert current.id == p1.id


def test_2_loading_changed_profile_creates_v2_and_unsets_v1(
    db_session_3a: Session, profile_user: User
) -> None:
    """2. Loading a changed profile creates version 2, version 1 stays and is no longer current."""
    d1 = {
        "skills": [{"name": "Python", "aliases": []}],
        "target_title_terms": ["Developer"],
        "experience_min_years": 0,
        "experience_max_years": 2,
    }
    p1, _ = save_user_profile(db_session_3a, profile_user.id, d1)
    assert p1.version == 1
    assert p1.is_current is True

    d2 = {
        "skills": [
            {"name": "Python", "aliases": []},
            {"name": "Go", "aliases": ["golang"]},
        ],
        "target_title_terms": ["Senior Developer"],
        "experience_min_years": 2,
        "experience_max_years": 5,
    }
    p2, created = save_user_profile(db_session_3a, profile_user.id, d2)
    assert created is True
    assert p2.version == 2
    assert p2.is_current is True

    db_session_3a.refresh(p1)
    assert p1.is_current is False

    current = get_current_profile(db_session_3a, profile_user.id)
    assert current is not None
    assert current.id == p2.id
    assert current.version == 2


def test_3_loading_identical_profile_creates_nothing_new(
    db_session_3a: Session, profile_user: User
) -> None:
    """3. Loading an identical profile creates nothing new."""
    data = {
        "skills": [{"name": "Rust", "aliases": []}],
        "target_title_terms": ["Rust Engineer"],
        "experience_min_years": 2,
        "experience_max_years": 5,
    }
    p1, created1 = save_user_profile(db_session_3a, profile_user.id, data)
    assert created1 is True
    assert p1.version == 1

    # Load again with identical data
    p2, created2 = save_user_profile(db_session_3a, profile_user.id, data)
    assert created2 is False
    assert p2.id == p1.id
    assert p2.version == 1

    all_profiles = db_session_3a.scalars(
        select(Profile).where(Profile.user_id == profile_user.id)
    ).all()
    assert len(all_profiles) == 1


def test_4_invalid_files_fail_with_clear_messages(
    db_session_3a: Session, profile_user: User
) -> None:
    """4. Invalid files fail with clear messages (empty skills, min > max, 1-char skill, no target terms)."""
    # Empty skills
    with pytest.raises(ValidationError) as exc:
        save_user_profile(
            db_session_3a,
            profile_user.id,
            {
                "skills": [],
                "target_title_terms": ["Engineer"],
                "experience_min_years": 1,
                "experience_max_years": 2,
            },
        )
    assert "Skills list must not be empty" in str(exc.value)

    # 1-char skill name
    with pytest.raises(ValidationError) as exc:
        save_user_profile(
            db_session_3a,
            profile_user.id,
            {
                "skills": [{"name": "C", "aliases": []}],
                "target_title_terms": ["Engineer"],
                "experience_min_years": 1,
                "experience_max_years": 2,
            },
        )
    assert "String should have at least 2 characters" in str(exc.value)

    # No target terms
    with pytest.raises(ValidationError) as exc:
        save_user_profile(
            db_session_3a,
            profile_user.id,
            {
                "skills": [{"name": "Python", "aliases": []}],
                "target_title_terms": [],
                "experience_min_years": 1,
                "experience_max_years": 2,
            },
        )
    assert "Must provide at least one target title term" in str(exc.value)

    # Min greater than max
    with pytest.raises(ValidationError) as exc:
        save_user_profile(
            db_session_3a,
            profile_user.id,
            {
                "skills": [{"name": "Python", "aliases": []}],
                "target_title_terms": ["Engineer"],
                "experience_min_years": 5,
                "experience_max_years": 2,
            },
        )
    assert "Minimum experience years cannot be greater than maximum" in str(exc.value)


def test_5_only_one_current_version_per_user_constraint(
    db_session_3a: Session, profile_user: User
) -> None:
    """5. Only one current version per user (enforced by partial unique index)."""
    p1 = Profile(
        id=uuid.uuid4(),
        user_id=profile_user.id,
        version=1,
        is_current=True,
        skills=[{"name": "Python", "aliases": []}],
        target_title_terms=["Dev"],
        experience_min_years=1,
        experience_max_years=2,
    )
    p2 = Profile(
        id=uuid.uuid4(),
        user_id=profile_user.id,
        version=2,
        is_current=True,  # Deliberate conflict
        skills=[{"name": "Python", "aliases": []}],
        target_title_terms=["Dev"],
        experience_min_years=1,
        experience_max_years=2,
    )
    db_session_3a.add(p1)
    db_session_3a.flush()

    db_session_3a.add(p2)
    from sqlalchemy.exc import IntegrityError

    with pytest.raises(IntegrityError):
        db_session_3a.flush()


def test_6_deleting_user_deletes_their_profiles(db_session_3a: Session) -> None:
    """6. Deleting the user deletes their profiles."""
    user = User(id=uuid.uuid4(), email="cascade_prof_test@example.com")
    db_session_3a.add(user)
    db_session_3a.flush()

    p = Profile(
        id=uuid.uuid4(),
        user_id=user.id,
        version=1,
        is_current=True,
        skills=[{"name": "Python", "aliases": []}],
        target_title_terms=["Dev"],
        experience_min_years=1,
        experience_max_years=2,
    )
    db_session_3a.add(p)
    db_session_3a.flush()

    db_session_3a.delete(user)
    db_session_3a.flush()

    assert (
        db_session_3a.scalar(select(Profile).where(Profile.user_id == user.id)) is None
    )
