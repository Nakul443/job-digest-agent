"""Main execution runner for the Job Detail Fetcher (Phase 5B)."""

import datetime
import logging
import time
import uuid
from typing import Any, Callable

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from jobagent.db.models import Job, JobDetail, JobSource, ParsedJob, Run, User
from jobagent.fetcher.client import FetchOutcome, fetch_job_url
from jobagent.fetcher.config import SOURCE_PRIORITY
from jobagent.profile import get_current_profile
from jobagent.runs import get_or_create_today_run
from jobagent.scorer import _contains_word_or_phrase

logger = logging.getLogger(__name__)


def _matches_any_term(text: str | None, terms: list[str] | None) -> bool:
    """Check if text contains any of the target/excluded terms."""
    if not text or not terms:
        return False
    for term in terms:
        if _contains_word_or_phrase(term, text):
            return True
    return False


def _get_sorted_job_links(job: Job) -> list[tuple[str, str]]:
    """Return list of (source_name, link_url) sorted by source priority.

    Priority order: wellfound (0), instahyre (1), indeed (2), naukri (3), linkedin (4), other (5).
    """
    links: list[tuple[str, str, int]] = []
    seen_urls: set[str] = set()

    if job.sources:
        for s in job.sources:
            src_name = s.source.lower() if s.source else "unknown"
            pjob = s.parsed_job
            url = None
            if pjob:
                url = pjob.link_clean or pjob.link_original
            if not url:
                url = job.link_clean or job.link_original

            if url and url not in seen_urls:
                seen_urls.add(url)
                prio = SOURCE_PRIORITY.get(src_name, 99)
                links.append((src_name, url, prio))

    # Fallback to direct job links if no source links were populated
    if not links:
        url = job.link_clean or job.link_original
        if url:
            links.append(("direct", url, 99))

    # Sort by priority ascending
    links.sort(key=lambda item: item[2])
    return [(src_name, url) for src_name, url, _ in links]


def process_unfetched_jobs(
    session: Session,
    user_id: uuid.UUID,
    client: httpx.Client | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> dict[str, int]:
    """Fetch job details for un-fetched normalized jobs for a user.

    Steps:
    1. Query candidate jobs where status = 'normalized' and last_sent_at is NULL.
    2. Cheap title pre-filter against profile's excluded_title_terms.
       Excluded jobs get detail_status = 'skipped_prefilter', job.status = 'detailed'.
    3. Order remaining jobs by priority: target title term match, source count, older first_seen_at.
    4. Take up to user_settings.daily_fetch_cap.
    5. For each job, try source links in priority order until description is fetched.
    6. Save job_details record and update job.status ('detailed' or 'expired').
    7. Update run counts for details_fetched, details_unavailable, details_expired.
    """
    if sleep_fn is None:
        sleep_fn = time.sleep
    user = session.get(User, user_id)
    if not user:
        raise ValueError(f"User {user_id} not found.")

    profile = get_current_profile(session, user_id)
    daily_cap = user.settings.daily_fetch_cap if user.settings else 100

    run = get_or_create_today_run(session, user_id)
    run.current_step = "fetcher_started"
    session.commit()

    # 1. Query normalized unsent jobs
    candidates = session.scalars(
        select(Job).where(
            Job.user_id == user_id,
            Job.status == "normalized",
            Job.last_sent_at.is_(None),
        )
    ).all()

    counts = {
        "candidate_jobs": len(candidates),
        "skipped_prefilter": 0,
        "fetched": 0,
        "unavailable": 0,
        "expired": 0,
        "leftovers": 0,
    }

    if not candidates:
        run.current_step = "fetcher_finished"
        session.commit()
        return counts

    # 2. Cheap pre-filter on title
    eligible_for_fetch: list[Job] = []
    excluded_terms = profile.excluded_title_terms if profile else []

    for job in candidates:
        if job.title and _matches_any_term(job.title, excluded_terms):
            # Save detail as skipped_prefilter
            existing_detail = session.scalar(
                select(JobDetail).where(JobDetail.job_id == job.id)
            )
            if existing_detail:
                existing_detail.detail_status = "skipped_prefilter"
                existing_detail.note = "Title matched excluded term"
                existing_detail.fetched_at = datetime.datetime.now(datetime.UTC)
            else:
                detail = JobDetail(
                    id=uuid.uuid4(),
                    user_id=user_id,
                    job_id=job.id,
                    detail_status="skipped_prefilter",
                    platform="unknown",
                    note="Title matched excluded term",
                    fetched_at=datetime.datetime.now(datetime.UTC),
                )
                session.add(detail)
            job.status = "detailed"
            counts["skipped_prefilter"] += 1
            session.commit()
        else:
            eligible_for_fetch.append(job)

    # 3. Priority ordering for the daily cap
    target_terms = profile.target_title_terms if profile else []

    def priority_sort_key(job: Job) -> tuple[int, int, datetime.datetime]:
        # 1. Target title term match first (0 = match, 1 = no match)
        target_prio = 0 if _matches_any_term(job.title, target_terms) else 1
        # 2. Seen on more sources first (negative count)
        source_count = len(job.sources) if job.sources else 0
        # 3. Older first_seen_at first
        seen_at = job.first_seen_at or datetime.datetime.now(datetime.UTC)
        return (target_prio, -source_count, seen_at)

    eligible_for_fetch.sort(key=priority_sort_key)

    to_fetch = eligible_for_fetch[:daily_cap]
    leftovers = eligible_for_fetch[daily_cap:]
    counts["leftovers"] = len(leftovers)

    # 4. Fetch each job in order
    for job in to_fetch:
        links = _get_sorted_job_links(job)
        best_outcome: FetchOutcome | None = None
        best_source_used: str | None = None

        if not links:
            best_outcome = FetchOutcome(
                detail_status="unavailable",
                note="No source link available for job",
            )
        else:
            for src_name, link_url in links:
                outcome = fetch_job_url(link_url, client=client, sleep_fn=sleep_fn)
                best_outcome = outcome
                best_source_used = src_name

                if outcome.detail_status == "fetched":
                    # Stop at first source link that yields a description
                    break
                elif outcome.detail_status == "expired":
                    # Explicitly closed or 404 on company page
                    break

        assert best_outcome is not None

        # 5. Save or update JobDetail
        existing_detail = session.scalar(
            select(JobDetail).where(JobDetail.job_id == job.id)
        )
        if existing_detail:
            existing_detail.detail_status = best_outcome.detail_status
            existing_detail.description_text = best_outcome.description_text
            existing_detail.final_link = best_outcome.final_link
            existing_detail.platform = best_outcome.platform
            existing_detail.source_used = best_source_used
            existing_detail.fetch_method = best_outcome.fetch_method
            existing_detail.http_status = best_outcome.http_status
            existing_detail.note = best_outcome.note
            existing_detail.fetched_at = datetime.datetime.now(datetime.UTC)
        else:
            new_detail = JobDetail(
                id=uuid.uuid4(),
                user_id=user_id,
                job_id=job.id,
                detail_status=best_outcome.detail_status,
                description_text=best_outcome.description_text,
                final_link=best_outcome.final_link,
                platform=best_outcome.platform,
                source_used=best_source_used,
                fetch_method=best_outcome.fetch_method,
                http_status=best_outcome.http_status,
                note=best_outcome.note,
                fetched_at=datetime.datetime.now(datetime.UTC),
            )
            session.add(new_detail)

        # 6. Update job status
        if best_outcome.detail_status == "expired":
            job.status = "expired"
            counts["expired"] += 1
        else:
            job.status = "detailed"
            if best_outcome.detail_status == "fetched":
                counts["fetched"] += 1
            else:
                counts["unavailable"] += 1

        session.commit()

    # 7. Update run counts
    run.details_fetched = (run.details_fetched or 0) + counts["fetched"]
    run.details_unavailable = (run.details_unavailable or 0) + counts["unavailable"]
    run.details_expired = (run.details_expired or 0) + counts["expired"]
    run.current_step = "fetcher_finished"
    session.commit()

    logger.info(
        "Fetcher finished for user %s: fetched=%d, unavailable=%d, expired=%d, skipped_prefilter=%d, leftovers=%d",
        user_id,
        counts["fetched"],
        counts["unavailable"],
        counts["expired"],
        counts["skipped_prefilter"],
        counts["leftovers"],
    )
    return counts
