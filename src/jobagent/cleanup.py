"""Retention cleanup stage for Phase 5A.

Sets raw_emails.html_body to NULL for emails older than user's retention_days
only if their status is 'parsed' or 'skipped'.
Emails with status 'unparsed', 'failed', or 'partial' are kept untouched.
Never deletes rows, only the HTML body.
Never touches parsed jobs, scores, or digests.
"""

import datetime
import logging
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from jobagent.db.models import RawEmail, Run, User, UserSettings

logger = logging.getLogger(__name__)


def cleanup_retention(session: Session, user: User, run: Run) -> tuple[str, str]:
    """Null out raw_emails.html_body for old parsed/skipped emails.

    Returns:
        tuple[str, str]: ("ok", note_string)
    """
    settings = session.get(UserSettings, user.id)
    retention_days = settings.retention_days if settings else 30

    cutoff_date = datetime.datetime.now(datetime.UTC) - datetime.timedelta(
        days=retention_days
    )

    # Find emails eligible for html_body cleanup:
    # 1. Belongs to this user
    # 2. received_at older than cutoff_date
    # 3. status in ('parsed', 'skipped')
    # 4. html_body is not already null
    stmt = (
        update(RawEmail)
        .where(
            RawEmail.user_id == user.id,
            RawEmail.received_at < cutoff_date,
            RawEmail.status.in_(["parsed", "skipped"]),
            RawEmail.html_body.is_not(None),
        )
        .values(html_body=None)
    )
    result = session.execute(stmt)
    cleaned_count = result.rowcount if result.rowcount is not None else 0
    session.commit()

    note = f"Cleaned {cleaned_count} old email bodies (retention: {retention_days}d)"
    logger.info("Cleanup completed for user %s: %s", user.id, note)
    return "ok", note
