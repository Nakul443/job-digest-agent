"""Parser runner: processes unparsed raw_emails and saves parsed_jobs."""

import logging
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from jobagent.db.models import ParsedJob, RawEmail, Run
from jobagent.parser.router import get_parser_for_source
from jobagent.runs import get_or_create_today_run

logger = logging.getLogger(__name__)


def process_unparsed_emails(session: Session, user_id: uuid.UUID) -> dict[str, int]:
    """Process all unparsed raw_emails for a user and extract parsed_jobs."""
    run = get_or_create_today_run(session, user_id)
    run.status = "running"
    run.current_step = "parser_started"
    session.commit()

    # Query all raw_emails where status == 'unparsed' for this user
    raw_emails = session.scalars(
        select(RawEmail)
        .where(RawEmail.user_id == user_id, RawEmail.status == "unparsed")
        .order_by(RawEmail.created_at.asc())
    ).all()

    counts = {
        "parsed": 0,
        "partial": 0,
        "failed": 0,
        "skipped": 0,
        "jobs_found": 0,
    }

    for raw_email in raw_emails:
        parser = get_parser_for_source(raw_email.source)
        if not parser:
            # Unknown source: mark skipped
            raw_email.status = "skipped"
            counts["skipped"] += 1
            session.commit()
            continue

        try:
            result = parser.parse(raw_email.html_body or "", subject=raw_email.subject)
        except Exception as exc:
            # Unexpected parser error: fail this email, don't crash the loop
            logger.exception("Parser crashed on email %s: %s", raw_email.id, exc)
            raw_email.status = "failed"
            raw_email.parser_version = getattr(parser, "PARSER_VERSION", "unknown")
            counts["failed"] += 1
            session.commit()
            continue

        raw_email.parser_version = result.parser_version

        # Outcome 1: Not a job alert
        if result.verdict == "not_a_job_alert":
            raw_email.status = "skipped"
            counts["skipped"] += 1
            session.commit()
            continue

        # Outcome 2: Zero jobs extracted or count mismatch
        jobs = result.jobs
        if not jobs:
            raw_email.status = "failed"
            counts["failed"] += 1
            session.commit()
            continue

        if result.stated_count is not None and len(jobs) != result.stated_count:
            # Count mismatch signal
            raw_email.status = "failed"
            counts["failed"] += 1
            session.commit()
            continue

        # Clean existing parsed jobs for this email (safe re-processing support)
        existing_parsed = session.scalars(
            select(ParsedJob).where(ParsedJob.raw_email_id == raw_email.id)
        ).all()
        for p in existing_parsed:
            session.delete(p)

        has_incomplete = False
        for job_item in jobs:
            if job_item.is_incomplete:
                has_incomplete = True

            parsed_job = ParsedJob(
                id=uuid.uuid4(),
                user_id=user_id,
                run_id=run.id,
                raw_email_id=raw_email.id,
                source=job_item.source,
                source_job_id=job_item.source_job_id,
                title_raw=job_item.title_raw,
                company_raw=job_item.company_raw,
                location_raw=job_item.location_raw,
                link_original=job_item.link_original,
                link_clean=job_item.link_clean,
                extras=job_item.extras,
                is_incomplete=job_item.is_incomplete,
                parser_version=job_item.parser_version,
                status="parsed",
            )
            session.add(parsed_job)
            counts["jobs_found"] += 1

        # Outcome 3 & 4: Parsed or Partial
        if has_incomplete:
            raw_email.status = "partial"
            counts["partial"] += 1
        else:
            raw_email.status = "parsed"
            counts["parsed"] += 1

        session.commit()

    # Update run counts and step
    run.emails_skipped = (run.emails_skipped or 0) + counts["skipped"]
    run.jobs_found = (run.jobs_found or 0) + counts["jobs_found"]
    run.current_step = "parser_finished"
    run.status = "completed"
    session.commit()

    logger.info(
        "Parser batch completed for user %s: parsed=%d, partial=%d, failed=%d, skipped=%d, jobs=%d",
        user_id,
        counts["parsed"],
        counts["partial"],
        counts["failed"],
        counts["skipped"],
        counts["jobs_found"],
    )
    return counts
