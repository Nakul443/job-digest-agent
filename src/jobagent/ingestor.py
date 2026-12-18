"""Gmail Ingestor component."""

import base64
import datetime
import email.utils
import logging
import time
import uuid
from typing import Any

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from sqlalchemy import select
from sqlalchemy.orm import Session

from jobagent.auth import load_user_gmail_credentials
from jobagent.db.models import RawEmail, Run, User, UserSettings
from jobagent.runs import get_or_create_today_run
from jobagent.source_config import get_sender_to_source_mapping, get_source_for_sender

logger = logging.getLogger(__name__)


def _extract_body_parts(payload: dict[str, Any]) -> tuple[str | None, str | None]:
    """Recursively extract html_body and text_body from Gmail payload."""
    html_body: str | None = None
    text_body: str | None = None

    mime_type = payload.get("mimeType", "")
    body_data = payload.get("body", {}).get("data")

    if body_data:
        try:
            decoded = base64.urlsafe_b64decode(body_data.encode("ASCII")).decode(
                "utf-8", errors="replace"
            )
            if "text/html" in mime_type:
                html_body = decoded
            elif "text/plain" in mime_type:
                text_body = decoded
        except Exception:
            pass

    parts = payload.get("parts", [])
    for part in parts:
        sub_html, sub_text = _extract_body_parts(part)
        if sub_html and not html_body:
            html_body = sub_html
        if sub_text and not text_body:
            text_body = sub_text

    return html_body, text_body


def _parse_message_headers(headers: list[dict[str, str]]) -> dict[str, str]:
    """Extract standard email headers into a dictionary."""
    result: dict[str, str] = {}
    for h in headers:
        name = h.get("name", "").lower()
        result[name] = h.get("value", "")
    return result


def _parse_received_date(
    date_header: str | None, internal_date: str | None
) -> datetime.datetime:
    """Parse received date from Date header or internalDate timestamp."""
    if date_header:
        try:
            parsed_tuple = email.utils.parsedate_to_datetime(date_header)
            if parsed_tuple.tzinfo is None:
                return parsed_tuple.replace(tzinfo=datetime.UTC)
            return parsed_tuple
        except Exception:
            pass
    if internal_date:
        try:
            ts = int(internal_date) / 1000.0
            return datetime.datetime.fromtimestamp(ts, tz=datetime.UTC)
        except Exception:
            pass
    return datetime.datetime.now(datetime.UTC)


def ingest_user_emails(
    session: Session,
    user_id: uuid.UUID,
    service: Any = None,
    max_retries: int = 3,
    sender_mapping: dict[str, str] | None = None,
) -> int:
    """Fetch job alert emails for user and store raw in database."""
    source_mapping = (
        sender_mapping if sender_mapping is not None else get_sender_to_source_mapping()
    )
    if not source_mapping:
        raise ValueError(
            "Source config is empty. You must confirm and add at least one sender address "
            "in src/jobagent/source_config.py before the Ingestor can run."
        )

    user = session.get(User, user_id)
    if not user:
        raise ValueError(f"User {user_id} not found")

    run = get_or_create_today_run(session, user_id)
    run.status = "running"
    run.current_step = "ingest_started"
    session.commit()

    # Load credentials if external service client is not provided (e.g. tests)
    gmail_service = service
    if gmail_service is None:
        creds = load_user_gmail_credentials(session, user_id)
        if not creds:
            user.needs_reauth = True
            run.status = "failed"
            run.current_step = "auth_failed"
            run.error_note = (
                "Gmail authentication token expired or revoked. Re-auth required."
            )
            run.ended_at = datetime.datetime.now(datetime.UTC)
            session.commit()
            logger.error("Gmail token invalid for user %s; marked run failed", user_id)
            return 0
        gmail_service = build("gmail", "v1", credentials=creds, cache_discovery=False)

    # Determine start date
    latest_raw_email = session.scalar(
        select(RawEmail)
        .where(RawEmail.user_id == user_id, RawEmail.received_at.is_not(None))
        .order_by(RawEmail.received_at.desc())
        .limit(1)
    )

    if latest_raw_email and latest_raw_email.received_at:
        start_date = latest_raw_email.received_at.date() - datetime.timedelta(days=1)
    else:
        settings = session.get(UserSettings, user_id)
        lookback_days = settings.first_run_lookback_days if settings else 7
        start_date = datetime.datetime.now(datetime.UTC).date() - datetime.timedelta(
            days=lookback_days
        )

    # Build Gmail query using sender allowlist and date
    from_query = " OR ".join(f"from:{sender}" for sender in source_mapping)
    date_query = f"after:{start_date.strftime('%Y/%m/%d')}"
    full_query = f"({from_query}) {date_query}"

    # Query message IDs with retry logic
    messages: list[dict[str, Any]] = []
    page_token: str | None = None

    for attempt in range(max_retries):
        try:
            while True:
                resp = (
                    gmail_service.users()
                    .messages()
                    .list(userId="me", q=full_query, pageToken=page_token)
                    .execute()
                )
                items = resp.get("messages", [])
                messages.extend(items)
                page_token = resp.get("nextPageToken")
                if not page_token:
                    break
            break
        except Exception as exc:
            # Check for auth failure during call
            exc_str = str(exc).lower()
            if (
                "invalid_grant" in exc_str
                or "token" in exc_str
                or "unauthorized" in exc_str
                or "credentials" in exc_str
            ):
                user.needs_reauth = True
                run.status = "failed"
                run.current_step = "auth_failed"
                run.error_note = (
                    f"Gmail authentication token expired or revoked. Error: {exc}"
                )
                run.ended_at = datetime.datetime.now(datetime.UTC)
                session.commit()
                logger.error("Gmail auth error for user %s: %s", user_id, exc)
                return 0

            if attempt == max_retries - 1:
                run.status = "failed"
                run.current_step = "network_error"
                run.error_note = (
                    f"Failed to list messages after {max_retries} retries: {exc}"
                )
                run.ended_at = datetime.datetime.now(datetime.UTC)
                session.commit()
                logger.error(
                    "Network error fetching messages for user %s: %s", user_id, exc
                )
                return 0
            time.sleep(2**attempt)

    if not messages:
        run.status = "completed"
        run.current_step = "ingest_finished"
        run.emails_read = 0
        run.ended_at = datetime.datetime.now(datetime.UTC)
        session.commit()
        logger.info("Zero new emails found for user %s", user_id)
        return 0

    # Retrieve existing message IDs for this user
    message_ids = [m["id"] for m in messages if "id" in m]
    existing_ids = set(
        session.scalars(
            select(RawEmail.gmail_message_id).where(
                RawEmail.user_id == user_id,
                RawEmail.gmail_message_id.in_(message_ids),
            )
        ).all()
    )

    new_saved_count = 0

    for msg_meta in messages:
        msg_id = msg_meta.get("id")
        if not msg_id or msg_id in existing_ids:
            continue

        # Download message details with retry
        msg_data = None
        for attempt in range(max_retries):
            try:
                msg_data = (
                    gmail_service.users()
                    .messages()
                    .get(userId="me", id=msg_id, format="full")
                    .execute()
                )
                break
            except (HttpError, OSError) as exc:
                if attempt == max_retries - 1:
                    logger.warning(
                        "Skipping email %s after retry failure: %s", msg_id, exc
                    )
                time.sleep(2**attempt)

        if not msg_data:
            continue

        payload = msg_data.get("payload", {})
        headers = _parse_message_headers(payload.get("headers", []))

        sender = headers.get("from")
        subject = headers.get("subject")
        received_at = _parse_received_date(
            headers.get("date"), msg_data.get("internalDate")
        )
        html_body, text_body = _extract_body_parts(payload)

        # Store html_body or plain-text if no HTML
        body_to_store = html_body if html_body is not None else text_body
        source_name = get_source_for_sender(sender, source_mapping)

        raw_email = RawEmail(
            id=uuid.uuid4(),
            user_id=user_id,
            run_id=run.id,
            gmail_message_id=msg_id,
            source=source_name,
            sender=sender,
            subject=subject,
            received_at=received_at,
            html_body=body_to_store,
            status="unparsed",
        )
        session.add(raw_email)
        existing_ids.add(msg_id)
        new_saved_count += 1

    # Update run counts and step
    run.emails_read = run.emails_read + new_saved_count
    run.current_step = "ingest_finished"
    run.status = "completed"
    run.ended_at = datetime.datetime.now(datetime.UTC)
    session.commit()

    logger.info(
        "Ingest completed for user %s: %d new emails saved", user_id, new_saved_count
    )
    return new_saved_count
