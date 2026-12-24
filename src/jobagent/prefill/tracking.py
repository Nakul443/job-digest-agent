"""Application tracking, job lookup by link, list-jobs, and artifact cleanup (Phase 6A)."""

import datetime
import logging
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from jobagent.config import get_settings
from jobagent.db.models import Application, Job, JobDetail, JobSource, Score
from jobagent.prefill.config import ARTIFACT_RETENTION_DAYS, USER_MARKABLE_STATUSES

logger = logging.getLogger(__name__)


@dataclass
class JobListingItem:
    """Summary row for the list-jobs command."""

    job_id: uuid.UUID
    title: str
    company: str
    score: int | None
    platform: str
    application_status: str


def lookup_job_by_link(
    session: Session,
    user_id: uuid.UUID,
    link: str,
) -> Job | None:
    """Resolve a job for a user by link: job_details.final_link -> job_sources.link_clean -> link_original."""
    clean_link = (link or "").strip()
    if not clean_link:
        return None

    # 1. Match job_details.final_link
    detail = session.scalar(
        select(JobDetail).where(
            JobDetail.user_id == user_id,
            JobDetail.final_link == clean_link,
        )
    )
    if detail:
        return session.get(Job, detail.job_id)

    # 2. Match job_sources.link_clean
    src_clean = session.scalar(
        select(JobSource).where(
            JobSource.user_id == user_id,
            JobSource.link_clean == clean_link,
        )
    )
    if src_clean:
        return session.get(Job, src_clean.job_id)

    # 3. Match job_sources.link_original
    src_orig = session.scalar(
        select(JobSource).where(
            JobSource.user_id == user_id,
            JobSource.link_original == clean_link,
        )
    )
    if src_orig:
        return session.get(Job, src_orig.job_id)

    return None


def list_recent_jobs(
    session: Session,
    user_id: uuid.UUID,
    limit: int = 20,
    platform: str | None = None,
) -> list[JobListingItem]:
    """List recent scored jobs (unsent or sent) for a user, newest first."""
    # Get latest score per job for this user
    scores = session.scalars(
        select(Score)
        .where(Score.user_id == user_id)
        .order_by(desc(Score.created_at))
    ).all()

    seen_job_ids: set[uuid.UUID] = set()
    items: list[JobListingItem] = []

    platform_filter = platform.strip().lower() if platform else None

    for s in scores:
        if s.job_id in seen_job_ids:
            continue
        seen_job_ids.add(s.job_id)

        job = session.get(Job, s.job_id)
        if not job or job.user_id != user_id:
            continue
        if job.status not in ("scored", "sent"):
            continue

        detail = session.scalar(
            select(JobDetail).where(
                JobDetail.user_id == user_id,
                JobDetail.job_id == job.id,
            )
        )
        plat = detail.platform if detail and detail.platform else "unknown"
        if platform_filter and plat.lower() != platform_filter:
            continue

        app = session.scalar(
            select(Application).where(
                Application.user_id == user_id,
                Application.job_id == job.id,
            )
        )
        app_status = app.status if app else "-"

        items.append(
            JobListingItem(
                job_id=job.id,
                title=job.title or "(no title)",
                company=job.company or "(no company)",
                score=s.score,
                platform=plat,
                application_status=app_status,
            )
        )
        if len(items) >= limit:
            break

    return items


def mark_application(
    session: Session,
    user_id: uuid.UUID,
    job_id: uuid.UUID,
    status: str,
    notes: str | None = None,
) -> Application:
    """Set an application's status (applied, interview, rejected) for a user's job."""
    status_clean = (status or "").strip().lower()
    if status_clean not in USER_MARKABLE_STATUSES:
        raise ValueError(
            f"Invalid status '{status}'. Allowed values: {', '.join(sorted(USER_MARKABLE_STATUSES))}."
        )

    job = session.scalar(
        select(Job).where(Job.id == job_id, Job.user_id == user_id)
    )
    if not job:
        raise ValueError(f"Job {job_id} not found for this user.")

    detail = session.scalar(
        select(JobDetail).where(
            JobDetail.user_id == user_id,
            JobDetail.job_id == job_id,
        )
    )
    platform = detail.platform if detail else None

    existing = session.scalar(
        select(Application).where(
            Application.user_id == user_id,
            Application.job_id == job_id,
        )
    )
    now = datetime.datetime.now(datetime.UTC)
    if existing:
        existing.status = status_clean
        if notes is not None:
            existing.notes = notes
        if platform and not existing.platform:
            existing.platform = platform
        existing.updated_at = now
        session.commit()
        logger.info("Updated application status for user %s to %s", user_id, status_clean)
        return existing

    app = Application(
        id=uuid.uuid4(),
        user_id=user_id,
        job_id=job_id,
        platform=platform,
        status=status_clean,
        notes=notes,
        created_at=now,
        updated_at=now,
    )
    session.add(app)
    session.commit()
    logger.info("Created application record for user %s with status %s", user_id, status_clean)
    return app


def get_prefill_artifact_dir(user_id: uuid.UUID, output_dir: str | None = None) -> Path:
    """Return OUTPUT_DIR/prefill/<user_id>/ directory, creating it if needed."""
    base = Path(output_dir) if output_dir else Path(get_settings().OUTPUT_DIR)
    target = base / "prefill" / str(user_id)
    target.mkdir(parents=True, exist_ok=True)
    return target


def cleanup_old_prefill_artifacts(
    user_id: uuid.UUID,
    retention_days: int = ARTIFACT_RETENTION_DAYS,
    output_dir: str | None = None,
) -> int:
    """Delete prefill artifacts older than retention_days for this user only."""
    base = Path(output_dir) if output_dir else Path(get_settings().OUTPUT_DIR)
    user_dir = base / "prefill" / str(user_id)
    if not user_dir.exists():
        return 0

    cutoff = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=retention_days)
    deleted = 0
    for path in user_dir.iterdir():
        if not path.is_file():
            continue
        mtime = datetime.datetime.fromtimestamp(path.stat().st_mtime, tz=datetime.UTC)
        if mtime < cutoff:
            try:
                path.unlink()
                deleted += 1
            except OSError:
                pass
    if deleted:
        logger.info("Cleaned up %d old prefill artifacts for user %s", deleted, user_id)
    return deleted
