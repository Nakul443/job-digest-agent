"""Scheduler and pipeline dispatcher for Phase 5A.

Orchestrates running the pipeline for each active user once per day.
Handles:
- User due evaluation (active status, run_time, max attempts, catch-up)
- Deterministic session-level PostgreSQL advisory locking per user
- Crash resumption for previously running runs
- Ordered execution of pipeline stages: ingest, parse, normalize, [fetch], score, build_excel, send, cleanup
- Recording per-stage outcomes in runs.stage_results and updating current_step, ended_at, error_note
- Deciding final run status (completed, partial, delivery_failed, failed)
"""

import datetime
import logging
import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from jobagent.cleanup import cleanup_retention
from jobagent.db.models import Run, User, UserSettings
from jobagent.db.session import get_engine, get_session_factory
from jobagent.excel import build_daily_digest
from jobagent.fetcher.runner import process_unfetched_jobs
from jobagent.ingestor import ingest_user_emails
from jobagent.normalizer import process_unnormalized_jobs
from jobagent.parser.runner import process_unparsed_emails
from jobagent.runs import get_or_create_today_run
from jobagent.scorer import process_unscored_jobs
from jobagent.sender import send_daily_digest

logger = logging.getLogger(__name__)

# Constants
MAX_DAILY_ATTEMPTS: int = 3


def derive_user_lock_key(user_id: uuid.UUID) -> int:
    """Deterministically derive a 64-bit signed integer for PostgreSQL advisory locks."""
    return int.from_bytes(user_id.bytes[:8], byteorder="big", signed=True)


def is_user_due(
    user: User, run: Run | None, now: datetime.datetime | None = None
) -> bool:
    """Check whether an active user is due to run.

    Conditions:
    1. users.status == 'active'
    2. Today's run is missing OR status in ('started', 'running', 'failed', 'delivery_failed')
    3. run.attempts < MAX_DAILY_ATTEMPTS
    4. If users.run_time is set (HH:MM 24-hr machine local time), current local time >= run_time.
       If run_time is None or empty, due at any time.
    5. No cutoff: being late never cancels the run.
    """
    if user.status != "active":
        return False

    if run is not None:
        if run.status in ("completed", "partial"):
            return False
        if run.status not in ("started", "running", "failed", "delivery_failed"):
            return False
        if run.attempts >= MAX_DAILY_ATTEMPTS:
            return False

    if user.run_time:
        if now is None:
            now = datetime.datetime.now()
        try:
            target_h, target_m = map(int, user.run_time.strip().split(":"))
            current_minute = now.hour * 60 + now.minute
            target_minute = target_h * 60 + target_m
            if current_minute < target_minute:
                return False
        except (ValueError, AttributeError):
            pass

    return True


# Default stage runner adapters converting each component to (session, user, run) -> (status, note)
def step_ingest(session: Session, user: User, run: Run) -> tuple[str, str]:
    """Ingest step adapter."""
    if user.needs_reauth:
        return "degraded", "needs re-auth"

    try:
        count = ingest_user_emails(session, user.id)
        session.refresh(user)
        session.refresh(run)
        if user.needs_reauth:
            return "degraded", "needs re-auth"
        if run.current_step == "network_error":
            return "degraded", run.error_note or "network error"
        return "ok", f"{count} emails"
    except Exception as exc:
        session.refresh(user)
        if user.needs_reauth:
            return "degraded", "needs re-auth"
        logger.warning("Ingest stage exception for user %s: %s", user.id, exc)
        return "degraded", str(exc)


def step_parse(session: Session, user: User, run: Run) -> tuple[str, str]:
    """Parse step adapter."""
    process_unparsed_emails(session, user.id)
    session.refresh(run)
    return "ok", f"{run.jobs_found} jobs found"


def step_normalize(session: Session, user: User, run: Run) -> tuple[str, str]:
    """Normalize step adapter."""
    process_unnormalized_jobs(session, user.id)
    session.refresh(run)
    return "ok", "normalized"


def step_fetch(session: Session, user: User, run: Run) -> tuple[str, str]:
    """Fetch step adapter."""
    try:
        counts = process_unfetched_jobs(session, user.id)
        session.refresh(run)
        return (
            "ok",
            f"fetched {counts.get('fetched', 0)}, unavailable {counts.get('unavailable', 0)}",
        )
    except Exception as exc:
        logger.warning("Fetcher step exception for user %s: %s", user.id, exc)
        return "degraded", str(exc)


def step_score(
    session: Session,
    user: User,
    run: Run,
    is_final_attempt: bool = False,
) -> tuple[str, str]:
    """Score step adapter."""
    try:
        counts = process_unscored_jobs(session, user.id)
        session.refresh(run)
        return "ok", f"scored {counts.get('scored', 0)}"
    except Exception as exc:
        exc_str = str(exc).lower()
        if (
            "unreachable" in exc_str
            or "connection" in exc_str
            or "health check" in exc_str
        ):
            if is_final_attempt:
                return "degraded", f"LLM provider unreachable: {exc}"
            return "retry_later", f"LLM provider unreachable: {exc}"
        return "failed", str(exc)


def step_build_excel(session: Session, user: User, run: Run) -> tuple[str, str]:
    """Build excel digest adapter."""
    try:
        digest = build_daily_digest(session, user.id)
        session.refresh(run)
        return "ok", f"digest {digest.file_path}"
    except Exception as exc:
        logger.error("Build excel failed for user %s: %s", user.id, exc)
        return "failed", str(exc)


def step_send(session: Session, user: User, run: Run) -> tuple[str, str]:
    """Send digest adapter."""
    try:
        res = send_daily_digest(session, user.id)
        session.refresh(run)
        if res.get("status") == "delivery_failed":
            return "failed", res.get("error", "delivery_failed")
        return "ok", "sent"
    except Exception as exc:
        logger.error("Send failed for user %s: %s", user.id, exc)
        return "failed", str(exc)


def step_cleanup(session: Session, user: User, run: Run) -> tuple[str, str]:
    """Retention cleanup adapter."""
    try:
        state, note = cleanup_retention(session, user, run)
        session.refresh(run)
        return state, note
    except Exception as exc:
        logger.warning("Retention cleanup error for user %s: %s", user.id, exc)
        return "degraded", str(exc)


# Central pipeline step list definition
PIPELINE_STEPS: list[tuple[str, Callable[..., tuple[str, str]]]] = [
    ("ingest", step_ingest),
    ("parse", step_parse),
    ("normalize", step_normalize),
    ("fetch", step_fetch),
    ("score", step_score),
    ("build_excel", step_build_excel),
    ("send", step_send),
    ("cleanup", step_cleanup),
]


def run_pipeline_for_user(
    session: Session,
    user: User,
    steps: list[tuple[str, Callable[..., tuple[str, str]]]] | None = None,
) -> str:
    """Execute the pipeline steps for a due user with lock already acquired.

    Returns the final run status: 'completed', 'partial', 'delivery_failed', or 'failed'.
    """
    if steps is None:
        steps = PIPELINE_STEPS

    today_date = datetime.datetime.now().date()
    # Note: get_or_create_today_run uses UTC date or machine date
    run = get_or_create_today_run(session, user.id)

    # Increment attempts and set status to running
    run.attempts = (run.attempts or 0) + 1
    run.status = "running"
    is_final_attempt = run.attempts >= MAX_DAILY_ATTEMPTS

    if run.stage_results is None:
        run.stage_results = {}
    stage_results: dict[str, Any] = dict(run.stage_results)
    session.commit()

    run_stopped_early = False
    stop_reason_state = ""
    last_error_note: str | None = None

    for step_name, step_fn in steps:
        run.current_step = step_name
        session.commit()

        # Call step function
        try:
            if step_name == "score":
                state, note = step_fn(
                    session, user, run, is_final_attempt=is_final_attempt
                )
            else:
                state, note = step_fn(session, user, run)
        except Exception as exc:
            state = "failed"
            note = str(exc)

        stage_results[step_name] = {"state": state, "note": note}
        run.stage_results = stage_results
        session.commit()

        if state == "retry_later":
            run_stopped_early = True
            stop_reason_state = "retry_later"
            last_error_note = note
            break
        elif state == "failed":
            last_error_note = note
            if step_name in ("build_excel", "send"):
                run_stopped_early = True
                stop_reason_state = "failed"
                break

    # Decide final status according to Section 8.5
    now_utc = datetime.datetime.now(datetime.UTC)
    run.ended_at = now_utc

    send_result = stage_results.get("send", {}).get("state")
    has_degraded = any(r.get("state") == "degraded" for r in stage_results.values())
    has_failed_step = any(r.get("state") == "failed" for r in stage_results.values())

    if stop_reason_state == "retry_later":
        final_status = "failed"
        run.error_note = last_error_note
    elif send_result == "failed":
        final_status = "delivery_failed"
        run.error_note = last_error_note
    elif stop_reason_state == "failed":
        final_status = "failed"
        run.error_note = last_error_note
    elif has_degraded or has_failed_step:
        final_status = "partial"
        if last_error_note:
            run.error_note = last_error_note
    else:
        final_status = "completed"

    run.status = final_status
    session.commit()

    return final_status


def dispatch_user(
    user_id: uuid.UUID,
    steps: list[tuple[str, Callable[..., tuple[str, str]]]] | None = None,
    engine: Any | None = None,
) -> tuple[str, str]:
    """Execute dispatch logic for a single user with PostgreSQL advisory locking.

    Returns:
        tuple[str, str]: (outcome_code, outcome_message)
        outcome_code can be: 'completed', 'partial', 'delivery_failed', 'failed', 'skipped', 'locked'
    """
    if engine is None:
        engine = get_engine()
    session_factory = get_session_factory(engine)

    # 1. Check if user is due (short session)
    with session_factory() as session:
        user = session.get(User, user_id)
        if not user or user.status != "active":
            return "skipped", f"User {user_id} not active"

        run = session.scalar(
            select(Run)
            .where(
                Run.user_id == user.id,
                Run.run_date == datetime.datetime.now(datetime.UTC).date(),
            )
            .order_by(Run.started_at.desc())
        )
        if not is_user_due(user, run):
            return "skipped", f"User {user.email} not due"

    # 2. Acquire PostgreSQL advisory lock on a dedicated connection
    lock_key = derive_user_lock_key(user_id)
    lock_conn = engine.connect()
    try:
        locked = lock_conn.execute(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": lock_key}
        ).scalar()

        if not locked:
            logger.info("Lock already held for user %s; skipping", user_id)
            return "locked", f"User {user_id} currently locked by another process"

        # 3. Execute run
        with session_factory() as run_session:
            user = run_session.get(User, user_id)
            if not user:
                return "failed", f"User {user_id} not found"
            final_status = run_pipeline_for_user(run_session, user, steps=steps)
            return final_status, f"Run finished with status: {final_status}"
    finally:
        try:
            lock_conn.execute(
                text("SELECT pg_advisory_unlock(:key)"), {"key": lock_key}
            )
        except Exception:
            pass
        lock_conn.close()


def dispatch_all_active_users(
    user_email: str | None = None,
    steps: list[tuple[str, Callable[..., tuple[str, str]]]] | None = None,
    engine: Any | None = None,
) -> list[tuple[str, str, str]]:
    """Dispatch due active users.

    Returns:
        list of (email, outcome_code, message)
    """
    if engine is None:
        engine = get_engine()
    session_factory = get_session_factory(engine)

    with session_factory() as session:
        query = select(User).where(User.status == "active")
        if user_email:
            query = query.where(User.email == user_email.strip())
        active_users = session.scalars(query).all()
        user_list = [(u.id, u.email) for u in active_users]

    results: list[tuple[str, str, str]] = []
    for uid, email in user_list:
        try:
            status, msg = dispatch_user(uid, steps=steps, engine=engine)
            results.append((email, status, msg))
            print(f"[{email}] outcome: {status} ({msg})")
            logger.info("[%s] outcome: %s (%s)", email, status, msg)
        except Exception as exc:
            logger.exception("Unexpected error dispatching user %s: %s", email, exc)
            results.append((email, "failed", str(exc)))
            print(f"[{email}] outcome: failed ({exc})")

    return results
