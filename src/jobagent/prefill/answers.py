"""Answers bank CRUD operations and interactive starter-set walkthrough (Phase 6A)."""

import datetime
import logging
import uuid
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from jobagent.db.models import AnswersBank
from jobagent.prefill.config import STARTER_ANSWERS
from jobagent.prefill.sensitive import find_country_dependent_terms

logger = logging.getLogger(__name__)

VALID_CATEGORIES = {"standard", "sensitive"}
VALID_SOURCES = {"starter", "user", "learned"}


def get_country_warning_message(matched_terms: list[str]) -> str:
    """Return a plain warning for country/currency-dependent answer patterns (Section 4.4)."""
    terms_str = ", ".join(matched_terms)
    return (
        f"WARNING: Your patterns include country/currency-dependent term(s): {terms_str}. "
        "This stored answer will be used for EVERY job that asks, regardless of country or currency."
    )


def upsert_answer(
    session: Session,
    user_id: uuid.UUID,
    key: str,
    question_patterns: list[str],
    answer: str,
    category: str = "standard",
    source: str = "user",
) -> AnswersBank:
    """Create or update an answers_bank entry for a user."""
    key_clean = key.strip()
    if not key_clean:
        raise ValueError("Answer key cannot be empty.")
    if category not in VALID_CATEGORIES:
        raise ValueError(f"Invalid category '{category}'. Must be one of {sorted(VALID_CATEGORIES)}.")
    if source not in VALID_SOURCES:
        raise ValueError(f"Invalid source '{source}'. Must be one of {sorted(VALID_SOURCES)}.")
    if not answer or not answer.strip():
        raise ValueError("Answer text cannot be empty.")

    patterns_clean = [p.strip() for p in question_patterns if p and p.strip()]

    existing = session.scalar(
        select(AnswersBank).where(
            AnswersBank.user_id == user_id,
            AnswersBank.key == key_clean,
        )
    )
    now = datetime.datetime.now(datetime.UTC)
    if existing:
        existing.question_patterns = patterns_clean
        existing.answer = answer.strip()
        existing.category = category
        existing.source = source
        existing.updated_at = now
        session.commit()
        logger.info("Updated answers_bank entry for user %s (category=%s)", user_id, category)
        return existing

    entry = AnswersBank(
        id=uuid.uuid4(),
        user_id=user_id,
        key=key_clean,
        question_patterns=patterns_clean,
        answer=answer.strip(),
        category=category,
        source=source,
        created_at=now,
        updated_at=now,
    )
    session.add(entry)
    session.commit()
    logger.info("Created answers_bank entry for user %s (category=%s)", user_id, category)
    return entry


def list_answers(
    session: Session,
    user_id: uuid.UUID,
) -> dict[str, list[AnswersBank]]:
    """Return all answers_bank entries for a user grouped by category ('standard', 'sensitive')."""
    rows = session.scalars(
        select(AnswersBank)
        .where(AnswersBank.user_id == user_id)
        .order_by(AnswersBank.key.asc())
    ).all()
    grouped: dict[str, list[AnswersBank]] = {"standard": [], "sensitive": []}
    for row in rows:
        grouped.setdefault(row.category, []).append(row)
    return grouped


def delete_answer(
    session: Session,
    user_id: uuid.UUID,
    key: str,
) -> bool:
    """Delete an answers_bank entry by key for a user. Returns True if deleted."""
    existing = session.scalar(
        select(AnswersBank).where(
            AnswersBank.user_id == user_id,
            AnswersBank.key == key.strip(),
        )
    )
    if not existing:
        return False
    session.delete(existing)
    session.commit()
    logger.info("Deleted answers_bank entry for user %s", user_id)
    return True


def run_answers_init(
    session: Session,
    user_id: uuid.UUID,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> dict[str, int]:
    """Interactive starter-set walkthrough (rerunnable, skippable, preserves existing entries)."""
    existing_map = {
        row.key: row
        for row in session.scalars(
            select(AnswersBank).where(AnswersBank.user_id == user_id)
        ).all()
    }

    saved = 0
    kept = 0
    skipped = 0

    output_fn("Answers Bank Starter Setup (press Enter to skip or keep existing value):")
    for key, default_patterns, category, prompt_label in STARTER_ANSWERS:
        existing = existing_map.get(key)
        if existing:
            prompt = f"  {prompt_label} [{existing.answer}]: "
        else:
            prompt = f"  {prompt_label}: "

        val = input_fn(prompt).strip()
        if not val:
            if existing:
                kept += 1
            else:
                skipped += 1
            continue

        # Check country-dependent warning for sensitive starter items like expected_ctc/current_ctc
        matched_terms = find_country_dependent_terms(default_patterns)
        if matched_terms:
            output_fn(f"  {get_country_warning_message(matched_terms)}")
            confirm = input_fn("  Save this answer anyway? [y/N]: ").strip().lower()
            if confirm not in ("y", "yes"):
                if existing:
                    kept += 1
                else:
                    skipped += 1
                continue

        patterns_to_use = existing.question_patterns if existing else default_patterns
        upsert_answer(
            session=session,
            user_id=user_id,
            key=key,
            question_patterns=patterns_to_use,
            answer=val,
            category=category,
            source="starter",
        )
        saved += 1

    return {"saved": saved, "kept": kept, "skipped": skipped}
