"""Deduplication logic for job records.

Implements three matching layers:
- Layer 1: Exact match on (user_id, source, source_job_id) via JobSource -> merge
- Layer 2: Exact match on (user_id, normalized_key) -> merge
- Layer 3: Fuzzy near-match using rapidfuzz (same company, similar title/location) -> flag only

Handles 30-day repost window for previously sent jobs.
"""

import datetime
import uuid
from typing import Any

from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.orm import Session

from jobagent.db.models import Job, JobSource, ParsedJob
from jobagent.normalizer import NormalizedJobData

# Named conservative threshold for Layer 3 fuzzy duplicate detection
FUZZY_MATCH_THRESHOLD: float = 85.0
REPOST_WINDOW_DAYS: int = 30


def _merge_extras(
    existing_extras: dict[str, Any] | None, new_extras: dict[str, Any] | None
) -> dict[str, Any]:
    """Merge new extras into existing extras without overwriting existing keys."""
    merged: dict[str, Any] = dict(existing_extras) if existing_extras else {}
    if new_extras:
        for k, v in new_extras.items():
            if k not in merged:
                merged[k] = v
    return merged


def _attach_source(
    session: Session,
    user_id: uuid.UUID,
    job_id: uuid.UUID,
    parsed_job: ParsedJob,
) -> JobSource:
    """Attach a JobSource record linking parsed_job to job."""
    # Check if this exact (job_id, parsed_job_id) link already exists
    existing = session.scalar(
        select(JobSource).where(
            JobSource.job_id == job_id,
            JobSource.parsed_job_id == parsed_job.id,
        )
    )
    if existing:
        return existing

    job_source = JobSource(
        id=uuid.uuid4(),
        user_id=user_id,
        job_id=job_id,
        parsed_job_id=parsed_job.id,
        source=parsed_job.source,
        source_job_id=parsed_job.source_job_id,
        link_original=parsed_job.link_original,
        link_clean=parsed_job.link_clean,
        seen_at=parsed_job.created_at,
    )
    session.add(job_source)
    return job_source


def _update_sent_job_status(job: Job) -> None:
    """Handle repost logic for jobs that were already sent."""
    if job.status != "sent":
        return

    now = datetime.datetime.now(datetime.timezone.utc)
    if job.last_sent_at:
        days_since_sent = (now - job.last_sent_at).days
        if days_since_sent > REPOST_WINDOW_DAYS:
            job.is_reposted = True
            job.status = "normalized"
        # If <= 30 days, do nothing (keep status as 'sent', do not re-queue)


def find_layer1_match(
    session: Session, user_id: uuid.UUID, source: str, source_job_id: str | None
) -> Job | None:
    """Layer 1: Find existing job by matching user_id + source + source_job_id."""
    if not source_job_id:
        return None

    stmt = (
        select(Job)
        .join(JobSource, JobSource.job_id == Job.id)
        .where(
            JobSource.user_id == user_id,
            JobSource.source == source,
            JobSource.source_job_id == source_job_id,
        )
        .limit(1)
    )
    return session.scalar(stmt)


def find_layer2_match(
    session: Session, user_id: uuid.UUID, normalized_key: str | None
) -> Job | None:
    """Layer 2: Find existing job by matching user_id + normalized_key."""
    if not normalized_key:
        return None

    stmt = (
        select(Job)
        .where(Job.user_id == user_id, Job.normalized_key == normalized_key)
        .limit(1)
    )
    return session.scalar(stmt)


def find_layer3_fuzzy_match(
    session: Session,
    user_id: uuid.UUID,
    norm: NormalizedJobData,
) -> Job | None:
    """Layer 3: Find potential fuzzy duplicate at same cleaned company with similar title/location."""
    if not norm.company or not norm.title:
        return None

    # Query existing jobs for this user at the same company
    candidates = session.scalars(
        select(Job).where(Job.user_id == user_id, Job.company == norm.company)
    ).all()

    for candidate in candidates:
        if not candidate.title:
            continue

        title_score = fuzz.token_sort_ratio(norm.title.lower(), candidate.title.lower())
        if title_score >= FUZZY_MATCH_THRESHOLD:
            # Check location compatibility: if both specify a location, compare similarity
            if norm.location and candidate.location:
                loc_score = fuzz.token_sort_ratio(
                    norm.location.lower(), candidate.location.lower()
                )
                if loc_score < 70.0:
                    continue  # Different cities/regions, skip fuzzy flag
            return candidate

    return None


def dedupe_and_store_job(
    session: Session,
    user_id: uuid.UUID,
    parsed_job: ParsedJob,
    norm: NormalizedJobData,
) -> tuple[Job, str]:
    """Deduplicate parsed job against existing jobs and store or update.

    Returns:
        (job, match_layer) where match_layer is "layer1", "layer2", "layer3_flagged", or "new"
    """
    # 1. Try Layer 1 (same source + source_job_id)
    matched_job = find_layer1_match(
        session, user_id, parsed_job.source, parsed_job.source_job_id
    )
    if matched_job:
        _attach_source(session, user_id, matched_job.id, parsed_job)
        matched_job.extras = _merge_extras(matched_job.extras, parsed_job.extras)
        _update_sent_job_status(matched_job)
        return matched_job, "layer1"

    # 2. Try Layer 2 (same normalized_key across sites)
    matched_job = find_layer2_match(session, user_id, norm.normalized_key)
    if matched_job:
        _attach_source(session, user_id, matched_job.id, parsed_job)
        matched_job.extras = _merge_extras(matched_job.extras, parsed_job.extras)
        _update_sent_job_status(matched_job)
        return matched_job, "layer2"

    # 3. Try Layer 3 (fuzzy near-match -> flag only, never auto-merge)
    fuzzy_duplicate = find_layer3_fuzzy_match(session, user_id, norm)

    # 4. Create new Job record
    new_job = Job(
        id=uuid.uuid4(),
        user_id=user_id,
        status="normalized",
        title_raw=parsed_job.title_raw,
        company_raw=parsed_job.company_raw,
        location_raw=parsed_job.location_raw,
        title=norm.title,
        company=norm.company,
        location=norm.location,
        work_mode=norm.work_mode,
        link_original=parsed_job.link_original,
        link_clean=parsed_job.link_clean,
        normalized_key=norm.normalized_key,
        possible_duplicate_of=fuzzy_duplicate.id if fuzzy_duplicate else None,
        is_reposted=False,
        extras=parsed_job.extras,
        first_seen_at=parsed_job.created_at,
    )
    session.add(new_job)
    session.flush()

    _attach_source(session, user_id, new_job.id, parsed_job)

    layer_tag = "layer3_flagged" if fuzzy_duplicate else "new"
    return new_job, layer_tag
