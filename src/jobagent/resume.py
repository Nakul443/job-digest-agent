"""Resume PDF handling, text extraction, draft generation, and onboarding confirmation."""

import hashlib
import json
import os
import shutil
import uuid
from pathlib import Path
from typing import Any

import pypdf
from sqlalchemy import event, select, update
from sqlalchemy.orm import Session

from jobagent.config import get_settings
from jobagent.db.models import Connection, Profile, ResumeFile, User
from jobagent.llm import health_check
from jobagent.llm.tasks.parse_resume import (
    MAX_RESUME_TEXT_CHARS,
    ParseResumeResult,
)
from jobagent.profile import (
    count_eligible_unscored_jobs,
    get_current_profile,
    save_user_profile,
)


def compute_bytes_sha256(content: bytes) -> str:
    """Compute sha256 hex digest of file bytes."""
    return hashlib.sha256(content).hexdigest()


def extract_text_from_pdf(pdf_path_or_bytes: str | Path | bytes) -> str:
    """Extract all text from a PDF file using pypdf.

    Returns:
        Extracted text string, stripped. Empty string if no extractable text.
    """
    if isinstance(pdf_path_or_bytes, (str, Path)):
        reader = pypdf.PdfReader(str(pdf_path_or_bytes))
    else:
        import io

        reader = pypdf.PdfReader(io.BytesIO(pdf_path_or_bytes))

    text_parts = []
    for page in reader.pages:
        page_text = page.extract_text()
        if page_text:
            text_parts.append(page_text)

    return "\n".join(text_parts).strip()


def save_resume_file(
    session: Session,
    user_id: uuid.UUID,
    file_path_or_bytes: str | Path | bytes,
    original_name: str,
) -> tuple[ResumeFile, bool]:
    """Store resume file in DATA_DIR and record in resume_files table.

    Returns:
        (resume_file, is_new)
    """
    if isinstance(file_path_or_bytes, bytes):
        raw_bytes = file_path_or_bytes
    else:
        with open(file_path_or_bytes, "rb") as f:
            raw_bytes = f.read()

    sha = compute_bytes_sha256(raw_bytes)

    # Check for existing duplicate by user_id and sha256
    existing = session.scalar(
        select(ResumeFile).where(
            ResumeFile.user_id == user_id,
            ResumeFile.sha256 == sha,
        )
    )
    if existing:
        return existing, False

    # Copy to DATA_DIR
    try:
        data_dir = Path(get_settings().DATA_DIR)
    except Exception:
        data_dir = Path("./data")
    data_dir.mkdir(parents=True, exist_ok=True)

    safe_original_name = Path(original_name).name
    stored_filename = f"{user_id}_{sha[:12]}_{safe_original_name}"
    dest_path = data_dir / stored_filename

    with open(dest_path, "wb") as f:
        f.write(raw_bytes)

    new_resume = ResumeFile(
        id=uuid.uuid4(),
        user_id=user_id,
        file_path=str(dest_path.resolve()),
        original_name=safe_original_name,
        sha256=sha,
        is_current=False,
    )
    session.add(new_resume)
    session.commit()
    return new_resume, True


def write_profile_draft(
    session: Session,
    user_id: uuid.UUID,
    resume_file: ResumeFile,
    parsed_result: ParseResumeResult,
    draft_path: str | Path = "profile_draft.json",
) -> dict[str, Any]:
    """Combine current profile preferences with parsed history and write profile_draft.json."""
    current_prof = get_current_profile(session, user_id)

    # Preferences: preserved from current profile, NEVER filled by LLM
    if current_prof:
        preferences = {
            "target_title_terms": list(current_prof.target_title_terms),
            "excluded_title_terms": list(current_prof.excluded_title_terms),
            "experience_min_years": current_prof.experience_min_years,
            "experience_max_years": current_prof.experience_max_years,
            "home_location_terms": list(current_prof.home_location_terms),
            "needs_sponsorship_abroad": current_prof.needs_sponsorship_abroad,
        }
    else:
        preferences = {
            "target_title_terms": [],
            "excluded_title_terms": [],
            "experience_min_years": 0,
            "experience_max_years": 5,
            "home_location_terms": [],
            "needs_sponsorship_abroad": True,
        }

    parsed_data = parsed_result.output.model_dump()

    draft = {
        "resume_file_id": str(resume_file.id),
        "source": "resume_llm",
        "skills": parsed_data.get("skills", []),
        "target_title_terms": preferences["target_title_terms"],
        "excluded_title_terms": preferences["excluded_title_terms"],
        "experience_min_years": preferences["experience_min_years"],
        "experience_max_years": preferences["experience_max_years"],
        "home_location_terms": preferences["home_location_terms"],
        "needs_sponsorship_abroad": preferences["needs_sponsorship_abroad"],
        "experience_entries": parsed_data.get("experience_entries", []),
        "education": parsed_data.get("education", []),
        "projects": parsed_data.get("projects", []),
        "links": parsed_data.get("links", []),
        "dropped_by_verification": parsed_result.dropped_by_verification,
    }

    path = Path(draft_path)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(draft, f, indent=2)

    return draft


def confirm_profile_from_draft(
    session: Session,
    user_id: uuid.UUID,
    draft_path: str | Path = "profile_draft.json",
) -> tuple[Profile, bool, int]:
    """Validate draft with Phase 3 rules, create new profile version, and report eligible rescore count.

    Returns:
        (profile, is_new_version, eligible_rescore_count)
    """
    path = Path(draft_path)
    if not path.exists():
        raise FileNotFoundError(f"Profile draft file not found at {path}")

    with open(path, "r", encoding="utf-8") as f:
        draft = json.load(f)

    # Save user profile (validates with Phase 3 ProfileSchema)
    resume_file_id = draft.get("resume_file_id")
    profile, is_new = save_user_profile(
        session=session,
        user_id=user_id,
        profile_data=draft,
        source="resume_llm",
        resume_file_id=resume_file_id,
    )

    if is_new and resume_file_id:
        rf_uuid = uuid.UUID(str(resume_file_id))
        # Mark all prior user resumes as is_current=False
        session.execute(
            update(ResumeFile)
            .where(ResumeFile.user_id == user_id, ResumeFile.is_current.is_(True))
            .values(is_current=False)
        )
        # Mark this resume as is_current=True
        session.execute(
            update(ResumeFile).where(ResumeFile.id == rf_uuid).values(is_current=True)
        )
        session.commit()

    eligible_rescore_count = count_eligible_unscored_jobs(
        session, user_id, profile.version
    )

    return profile, is_new, eligible_rescore_count


def check_onboarding_readiness(session: Session, user_id: uuid.UUID) -> dict[str, Any]:
    """Inspect and report user onboarding readiness without activating the user."""
    user = session.get(User, user_id)
    if not user:
        raise ValueError(f"User {user_id} not found.")

    profile = get_current_profile(session, user_id)
    has_profile = profile is not None
    target_terms_count = len(profile.target_title_terms) if profile else 0
    has_target_terms = target_terms_count > 0

    gmail_conn = session.scalar(
        select(Connection).where(
            Connection.user_id == user_id, Connection.kind == "gmail"
        )
    )
    has_gmail = gmail_conn is not None

    llm_health = health_check(user, session)
    has_llm = llm_health.healthy

    has_recipient_email = bool(user.email and user.email.strip())

    all_ready = (
        has_profile
        and has_target_terms
        and has_gmail
        and has_llm
        and has_recipient_email
    )

    return {
        "ready": all_ready,
        "current_profile": has_profile,
        "target_terms_count": target_terms_count,
        "has_target_terms": has_target_terms,
        "gmail_connected": has_gmail,
        "llm_healthy": has_llm,
        "llm_provider": user.settings.llm_provider if user.settings else "ollama",
        "llm_model": user.settings.llm_model if user.settings else "qwen2.5:7b",
        "llm_message": llm_health.message,
        "recipient_email": user.email,
        "has_recipient_email": has_recipient_email,
    }


# Cleanup hook: delete stored file when ResumeFile row is deleted
@event.listens_for(ResumeFile, "after_delete")
def _delete_stored_file_on_row_delete(mapper, connection, target: ResumeFile) -> None:
    if target.file_path and os.path.exists(target.file_path):
        try:
            os.remove(target.file_path)
        except OSError:
            pass
