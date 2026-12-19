"""Profile loading, validation, and version management."""

import json
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from jobagent.db.models import Profile, User


class SkillItem(BaseModel):
    """Individual skill with optional aliases."""

    name: str = Field(
        ..., min_length=2, description="Name of the skill, minimum 2 characters"
    )
    aliases: list[str] = Field(
        default_factory=list, description="Alternative names for this skill"
    )


class ProfileSchema(BaseModel):
    """Schema for validating user profile data matching Section 7.1 & 8."""

    skills: list[SkillItem] = Field(..., description="List of skills and their aliases")
    target_title_terms: list[str] = Field(..., description="Target job title keywords")
    excluded_title_terms: list[str] = Field(
        default_factory=list, description="Excluded job title terms"
    )
    experience_min_years: int = Field(
        ..., ge=0, description="Minimum years of experience"
    )
    experience_max_years: int = Field(
        ..., ge=0, description="Maximum years of experience"
    )
    home_location_terms: list[str] = Field(
        default_factory=list, description="Home country/city names"
    )
    needs_sponsorship_abroad: bool = Field(
        default=True, description="Whether sponsorship is required abroad"
    )

    @field_validator("skills")
    @classmethod
    def validate_skills_not_empty(cls, v: list[SkillItem]) -> list[SkillItem]:
        if not v:
            raise ValueError("Skills list must not be empty.")
        return v

    @field_validator("target_title_terms")
    @classmethod
    def validate_target_titles_not_empty(cls, v: list[str]) -> list[str]:
        if not v or not any(t.strip() for t in v):
            raise ValueError("Must provide at least one target title term.")
        return [t.strip() for t in v if t.strip()]

    @model_validator(mode="after")
    def validate_experience_range(self) -> "ProfileSchema":
        if self.experience_min_years > self.experience_max_years:
            raise ValueError(
                "Minimum experience years cannot be greater than maximum experience years."
            )
        return self


def load_profile_from_file(file_path: str | Path) -> dict[str, Any]:
    """Read and validate profile JSON from a file path."""
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"Profile file not found at {path}")

    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)

    validated = ProfileSchema.model_validate(data)
    return validated.model_dump()


def get_current_profile(session: Session, user_id: uuid.UUID) -> Profile | None:
    """Retrieve the current active profile for a user."""
    stmt = (
        select(Profile)
        .where(Profile.user_id == user_id, Profile.is_current.is_(True))
        .limit(1)
    )
    return session.scalar(stmt)


def _is_profile_identical(current: Profile, new_data: dict[str, Any]) -> bool:
    """Check if the new profile content is identical to the current profile."""
    current_skills = current.skills
    new_skills = [
        s.model_dump() if hasattr(s, "model_dump") else s for s in new_data["skills"]
    ]

    return (
        current_skills == new_skills
        and current.target_title_terms == new_data["target_title_terms"]
        and current.excluded_title_terms == new_data["excluded_title_terms"]
        and current.experience_min_years == new_data["experience_min_years"]
        and current.experience_max_years == new_data["experience_max_years"]
        and current.home_location_terms == new_data["home_location_terms"]
        and current.needs_sponsorship_abroad == new_data["needs_sponsorship_abroad"]
    )


def save_user_profile(
    session: Session,
    user_id: uuid.UUID,
    profile_data: dict[str, Any],
) -> tuple[Profile, bool]:
    """Validate and save a profile version.

    If identical to current version, returns (current_profile, False).
    Otherwise increments version, sets is_current=True, and returns (new_profile, True).
    """
    user = session.get(User, user_id)
    if not user:
        raise ValueError(f"User {user_id} does not exist")

    validated = ProfileSchema.model_validate(profile_data)
    dumped = validated.model_dump()

    current = get_current_profile(session, user_id)
    if current and _is_profile_identical(current, dumped):
        return current, False

    # Determine next version
    current_max_version = session.scalar(
        select(func.coalesce(func.max(Profile.version), 0)).where(
            Profile.user_id == user_id
        )
    )
    next_version = (current_max_version or 0) + 1

    # Mark existing active profiles as inactive
    session.execute(
        update(Profile)
        .where(Profile.user_id == user_id, Profile.is_current.is_(True))
        .values(is_current=False)
    )

    new_profile = Profile(
        id=uuid.uuid4(),
        user_id=user_id,
        version=next_version,
        is_current=True,
        skills=dumped["skills"],
        target_title_terms=dumped["target_title_terms"],
        excluded_title_terms=dumped["excluded_title_terms"],
        experience_min_years=dumped["experience_min_years"],
        experience_max_years=dumped["experience_max_years"],
        home_location_terms=dumped["home_location_terms"],
        needs_sponsorship_abroad=dumped["needs_sponsorship_abroad"],
    )
    session.add(new_profile)
    session.commit()
    return new_profile, True
