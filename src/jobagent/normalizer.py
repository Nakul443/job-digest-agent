"""Normalizer for job records.

Cleans company name, job title, location, and extracts work mode.
Builds normalized_key without modifying raw values.
"""

import logging
import re
import uuid
from dataclasses import dataclass

from sqlalchemy.orm import Session

# Suffixes seen in real fixtures and standard variants
COMPANY_SUFFIXES = [
    r"pvt\.?\s*ltd\.?",
    r"ltd\.?",
    r"llc\.?",
    r"inc\.?",
    r"corp\.?",
    r"corporation",
    r"technologies",
    r"tech",
    r"solutions",
    r"group",
    r"software",
]

_COMPANY_SUFFIX_REGEX = re.compile(
    r"\s*(?:,\s*)?(?:" + "|".join(COMPANY_SUFFIXES) + r")[.\s]*$",
    re.IGNORECASE,
)


@dataclass
class NormalizedJobData:
    """Cleaned job fields ready for deduplication."""

    title: str | None
    company: str | None
    location: str | None
    work_mode: str | None
    normalized_key: str | None


def clean_company_name(raw_company: str | None) -> str | None:
    """Clean company name by stripping legal suffixes, collapsing spaces, and standardizing casing."""
    if not raw_company or not raw_company.strip():
        return None

    cleaned = " ".join(raw_company.strip().split())

    # Iteratively strip matched company suffixes from the end
    prev = None
    while prev != cleaned:
        prev = cleaned
        cleaned = _COMPANY_SUFFIX_REGEX.sub("", cleaned).strip()

    # Title-case if all-caps or all-lower, preserving mixed-case acronyms
    if cleaned.isupper() or cleaned.islower():
        cleaned = cleaned.title()

    return cleaned or None


def clean_job_title(raw_title: str | None) -> str | None:
    """Clean job title by collapsing whitespace and stripping trailing hiring noise."""
    if not raw_title or not raw_title.strip():
        return None

    cleaned = " ".join(raw_title.strip().split())

    # Remove seasonal/hiring batch tags like '-December Hiring 2026', '(Immediate Joiner)', etc.
    cleaned = re.sub(
        r"\s*-\s*[A-Za-z]+\s+Hiring(?:\s+\d{4})?\b", "", cleaned, flags=re.IGNORECASE
    )
    cleaned = re.sub(
        r"\s*\((?:immediate\s+joiner|urgently\s+hiring|hiring\s+now)\)",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = " ".join(cleaned.strip().split())

    if cleaned.isupper() or cleaned.islower():
        cleaned = cleaned.title()

    return cleaned or None


def clean_location_and_work_mode(
    raw_location: str | None,
) -> tuple[str | None, str | None]:
    """Clean location string and extract work mode ('remote', 'hybrid', 'onsite')."""
    if not raw_location or not raw_location.strip():
        return None, None

    cleaned = " ".join(raw_location.strip().split())
    loc_lower = cleaned.lower()

    work_mode: str | None = None
    if "remote" in loc_lower:
        work_mode = "remote"
    elif "hybrid" in loc_lower:
        work_mode = "hybrid"
    elif "on-site" in loc_lower or "onsite" in loc_lower:
        work_mode = "onsite"

    # Clean parentheses like "(Remote)", "(On-site)", "(Hybrid)" from location text
    cleaned_loc = re.sub(
        r"\s*\((?:remote|hybrid|on-site|onsite)\)", "", cleaned, flags=re.IGNORECASE
    )
    cleaned_loc = " ".join(cleaned_loc.strip().split())

    if cleaned_loc.isupper() or cleaned_loc.islower():
        cleaned_loc = cleaned_loc.title()

    return (cleaned_loc or None), work_mode


def build_normalized_key(
    company: str | None, title: str | None, location: str | None
) -> str | None:
    """Build deterministic key for layer 2 deduplication."""
    if not company and not title:
        return None

    c_part = (company or "").lower().strip()
    t_part = (title or "").lower().strip()
    l_part = (location or "").lower().strip()

    return f"{c_part}::{t_part}::{l_part}"


def normalize_job(
    company_raw: str | None,
    title_raw: str | None,
    location_raw: str | None,
) -> NormalizedJobData:
    """Normalize raw job attributes into clean values and normalized_key."""
    company = clean_company_name(company_raw)
    title = clean_job_title(title_raw)
    location, work_mode = clean_location_and_work_mode(location_raw)
    norm_key = build_normalized_key(company, title, location)

    return NormalizedJobData(
        title=title,
        company=company,
        location=location,
        work_mode=work_mode,
        normalized_key=norm_key,
    )


def process_unnormalized_jobs(session: Session, user_id: uuid.UUID) -> dict[str, int]:
    """Pick up parsed_jobs where status = 'parsed', normalize and dedupe into jobs table."""
    from sqlalchemy import select

    from jobagent.db.models import ParsedJob
    from jobagent.deduper import dedupe_and_store_job
    from jobagent.runs import get_or_create_today_run

    logger = logging.getLogger(__name__)

    run = get_or_create_today_run(session, user_id)
    run.status = "running"
    run.current_step = "normalizer_started"
    session.commit()

    parsed_jobs = session.scalars(
        select(ParsedJob)
        .where(ParsedJob.user_id == user_id, ParsedJob.status == "parsed")
        .order_by(ParsedJob.created_at.asc())
    ).all()

    counts = {
        "parsed_in": len(parsed_jobs),
        "unique_jobs_out": 0,
        "layer1_merges": 0,
        "layer2_merges": 0,
        "fuzzy_flagged": 0,
        "reposts": 0,
    }

    created_job_ids = set()

    for pjob in parsed_jobs:
        norm = normalize_job(pjob.company_raw, pjob.title_raw, pjob.location_raw)
        job, layer = dedupe_and_store_job(session, user_id, pjob, norm)

        if layer == "layer1":
            counts["layer1_merges"] += 1
        elif layer == "layer2":
            counts["layer2_merges"] += 1
        elif layer == "layer3_flagged":
            counts["fuzzy_flagged"] += 1

        if job.is_reposted:
            counts["reposts"] += 1

        created_job_ids.add(job.id)
        pjob.status = "normalized"
        session.commit()

    counts["unique_jobs_out"] = len(created_job_ids)
    run.current_step = "normalizer_finished"
    run.status = "completed"
    session.commit()

    logger.info(
        "Normalizer completed for user %s: parsed_in=%d, unique_out=%d, l1=%d, l2=%d, fuzzy=%d",
        user_id,
        counts["parsed_in"],
        counts["unique_jobs_out"],
        counts["layer1_merges"],
        counts["layer2_merges"],
        counts["fuzzy_flagged"],
    )
    return counts
