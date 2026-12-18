"""Helper to get or create today's run record for a user."""

import datetime
import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from jobagent.db.models import Run


def get_or_create_today_run(session: Session, user_id: uuid.UUID) -> Run:
    """Get or create today's runs record respecting unique(user_id, run_date)."""
    today = datetime.datetime.now(datetime.UTC).date()

    # Try selecting existing run first
    existing = session.scalar(
        select(Run).where(Run.user_id == user_id, Run.run_date == today)
    )
    if existing:
        return existing

    # Perform upsert to safely handle concurrent creation
    stmt = (
        insert(Run)
        .values(
            id=uuid.uuid4(),
            user_id=user_id,
            run_date=today,
            status="started",
            current_step="initialized",
        )
        .on_conflict_do_nothing(index_elements=["user_id", "run_date"])
    )
    session.execute(stmt)
    session.commit()

    run = session.scalar(
        select(Run).where(Run.user_id == user_id, Run.run_date == today)
    )
    if run is None:
        raise RuntimeError("Failed to obtain today's run record")
    return run
