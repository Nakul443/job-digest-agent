"""Pluggable email sender interface and Gmail SMTP implementation."""

import datetime
import logging
import smtplib
import time
import uuid
from email import encoders
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from jobagent.config import get_settings
from jobagent.db.models import Digest, RawEmail, Run, Score, User, UserSettings
from jobagent.excel import MAX_JOBS_CAP, build_daily_digest, pick_best_and_other_links
from jobagent.runs import get_or_create_today_run

logger = logging.getLogger(__name__)


class EmailSender(Protocol):
    """Protocol for pluggable email senders."""

    def send_email(
        self,
        recipient: str,
        subject: str,
        body_text: str,
        attachment_path: str | Path | None = None,
    ) -> None:
        """Send an email to recipient with subject, body, and optional attachment."""
        ...


class GmailSMTPSender:
    """Sender implementation using Gmail SMTP over SSL."""

    def __init__(self, user: str | None = None, password: str | None = None):
        settings = get_settings()
        self.user = user or settings.SMTP_USER
        self.password = password or settings.SMTP_APP_PASSWORD

    def send_email(
        self,
        recipient: str,
        subject: str,
        body_text: str,
        attachment_path: str | Path | None = None,
    ) -> None:
        """Send email via smtp.gmail.com:465 over SSL."""
        if not self.user or not self.password:
            raise ValueError(
                "Missing Gmail SMTP credentials: SMTP_USER and SMTP_APP_PASSWORD "
                "must be configured in environment or .env"
            )

        msg = MIMEMultipart()
        msg["From"] = self.user
        msg["To"] = recipient
        msg["Subject"] = subject

        msg.attach(MIMEText(body_text, "plain", "utf-8"))

        if attachment_path:
            path = Path(attachment_path)
            if path.exists():
                with open(path, "rb") as f:
                    part = MIMEBase(
                        "application",
                        "vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                    part.set_payload(f.read())
                encoders.encode_base64(part)
                part.add_header(
                    "Content-Disposition", f"attachment; filename={path.name}"
                )
                msg.attach(part)

        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(self.user, self.password)
            server.send_message(msg)


def get_sender(sender_name: str | None = None) -> EmailSender:
    """Return an email sender instance for the given sender name."""
    name = (sender_name or "gmail_smtp").strip().lower()
    if name == "gmail_smtp":
        return GmailSMTPSender()
    raise ValueError(
        f"Unknown email sender: '{sender_name}'. Only 'gmail_smtp' is supported."
    )


def format_digest_subject(
    run_date: datetime.date, job_count: int, top_score: int | None
) -> str:
    """Build standardized email subject line per Section 11.2."""
    day = run_date.strftime("%d").lstrip("0")
    month = run_date.strftime("%B")
    date_formatted = f"{day} {month}"

    if job_count == 0:
        return f"Job digest, {date_formatted}: nothing new today"

    top_str = str(top_score) if top_score is not None else "N/A"
    return f"Job digest, {date_formatted}: {job_count} new jobs, top match {top_str}"


def format_digest_body(
    job_count: int,
    scored_70_plus_count: int,
    top_3_jobs: list[dict[str, Any]],
    needs_reauth: bool = False,
    failed_emails_count: int = 0,
    partial_emails_count: int = 0,
    limited_info_count: int = 0,
    llm_failed_count: int = 0,
    llm_unreachable: bool = False,
) -> str:
    """Build short plain-text email body per Section 11.2."""
    lines: list[str] = []

    if job_count == 0:
        lines.append("No new jobs matched your profile in today's run.")
    else:
        lines.append(
            f"Found {job_count} new jobs today ({scored_70_plus_count} scored 70 or above)."
        )
        lines.append("")
        lines.append("Top matches:")
        for idx, j in enumerate(top_3_jobs, start=1):
            title = j.get("title") or "Unknown Title"
            company = j.get("company") or "Unknown Company"
            score = j.get("score", 0)
            link = j.get("link") or "No link"
            lines.append(f"{idx}. {title} at {company} (Score: {score}) - {link}")

    # Attention lines (only when true)
    attention_lines: list[str] = []
    if needs_reauth:
        attention_lines.append(
            "Action required: Your Gmail connection needs re-authorization."
        )
    if failed_emails_count > 0 or partial_emails_count > 0:
        parts = []
        if failed_emails_count > 0:
            parts.append(f"{failed_emails_count} failed to parse")
        if partial_emails_count > 0:
            parts.append(f"{partial_emails_count} partially parsed")
        attention_lines.append(f"Notice: {', '.join(parts)} during this run.")
    if limited_info_count > 0:
        attention_lines.append(
            f"Notice: {limited_info_count} jobs were scored on limited information."
        )
    if llm_failed_count > 0:
        attention_lines.append(
            f"Notice: {llm_failed_count} jobs were scored by rules only because the LLM failed."
        )
    if llm_unreachable:
        attention_lines.append(
            "Notice: Scoring step stopped because the LLM provider was unreachable."
        )

    if attention_lines:
        lines.append("")
        lines.append("Attention:")
        for att in attention_lines:
            lines.append(f"- {att}")

    return "\n".join(lines)


def send_daily_digest(
    session: Session,
    user_id: uuid.UUID,
    run_id: uuid.UUID | None = None,
    sender: EmailSender | None = None,
    max_retries: int = 3,
) -> dict[str, Any]:
    """Deliver daily job digest to user email via configured sender."""
    user = session.get(User, user_id)
    if not user:
        raise ValueError(f"User {user_id} not found")

    settings = session.get(UserSettings, user_id)
    send_empty = settings.send_empty_day_email if settings else True
    configured_sender_name = settings.sender if settings else "gmail_smtp"

    email_client = sender or get_sender(configured_sender_name)

    if run_id:
        run = session.get(Run, run_id)
        if not run:
            raise ValueError(f"Run {run_id} not found")
    else:
        run = get_or_create_today_run(session, user_id)

    # Fetch or build digest
    digest = session.scalar(select(Digest).where(Digest.run_id == run.id))
    if not digest:
        digest = build_daily_digest(session, user_id, run_id=run.id)

    # Enforce: one email per run
    if digest.status == "sent":
        logger.info("Digest for run %s already sent; skipping", run.id)
        return {"status": "already_sent", "sent": False}

    # Query scores for this run ordered by score desc
    scores = session.scalars(
        select(Score).where(Score.run_id == run.id).order_by(Score.score.desc())
    ).all()
    job_count = len(scores)

    # Handle zero jobs and send_empty_day_email = False
    if job_count == 0 and not send_empty:
        digest.delivery_note = (
            "Skipped sending: zero jobs found and send_empty_day_email is false."
        )
        session.commit()
        logger.info("Skipped empty day email for user %s per user_settings", user_id)
        return {"status": "skipped_empty", "sent": False}

    # Top score and 70+ count
    top_score = scores[0].score if scores else None
    scored_70_plus_count = sum(1 for s in scores if s.score >= 70)

    # Top 3 jobs formatted
    top_3: list[dict[str, Any]] = []
    for s in scores[:3]:
        job = s.job
        sources_list = []
        if job and job.sources:
            for src in job.sources:
                sources_list.append(
                    {
                        "source": src.source,
                        "link_clean": src.link_clean,
                        "link_original": src.link_original,
                    }
                )
        apply_link, _ = pick_best_and_other_links(sources_list)
        top_3.append(
            {
                "title": job.title if job else None,
                "company": job.company if job else None,
                "score": s.score,
                "link": apply_link,
            }
        )

    # Attention line counts
    raw_emails_run = session.scalars(
        select(RawEmail).where(RawEmail.run_id == run.id)
    ).all()
    failed_emails = sum(1 for e in raw_emails_run if e.status == "failed")
    partial_emails = sum(1 for e in raw_emails_run if e.status == "partial")
    limited_info_count = sum(1 for s in scores if "limited_info" in (s.flags or []))
    llm_failed_count = sum(1 for s in scores if s.llm_status == "failed")
    llm_unreachable = bool(
        run.current_step == "scorer_stopped_llm_unreachable"
        or (run.error_note and "unreachable" in run.error_note.lower())
    )

    subject = format_digest_subject(run.run_date, job_count, top_score)
    body = format_digest_body(
        job_count=job_count,
        scored_70_plus_count=scored_70_plus_count,
        top_3_jobs=top_3,
        needs_reauth=user.needs_reauth,
        failed_emails_count=failed_emails,
        partial_emails_count=partial_emails,
        limited_info_count=limited_info_count,
        llm_failed_count=llm_failed_count,
        llm_unreachable=llm_unreachable,
    )

    # Delivery with retries
    sent_successfully = False
    last_error: Exception | None = None

    for attempt in range(max_retries):
        try:
            email_client.send_email(
                recipient=user.email,
                subject=subject,
                body_text=body,
                attachment_path=digest.file_path,
            )
            sent_successfully = True
            break
        except Exception as exc:
            last_error = exc
            logger.warning("Attempt %d to send digest failed: %s", attempt + 1, exc)
            if attempt < max_retries - 1:
                time.sleep(2**attempt)

    now = datetime.datetime.now(datetime.UTC)

    if sent_successfully:
        digest.status = "sent"
        digest.sent_at = now
        digest.delivery_note = None

        # Only jobs appearing in main tab (top 200) become 'sent'
        main_tab_scores = scores[:MAX_JOBS_CAP]
        for s in main_tab_scores:
            if s.job:
                s.job.status = "sent"
                s.job.last_sent_at = now

        # Update run jobs_sent count
        run.jobs_sent = len(main_tab_scores)

        # Set run status to completed only if started or running
        if run.status in ("started", "running"):
            run.status = "completed"
        run.ended_at = now
        session.commit()

        logger.info("Digest successfully sent to %s for run %s", user.email, run.id)
        return {"status": "sent", "sent": True, "jobs_sent": len(main_tab_scores)}
    else:
        err_msg = f"Delivery failed after {max_retries} attempts: {last_error}"
        digest.status = "delivery_failed"
        digest.delivery_note = err_msg
        run.status = "delivery_failed"
        run.error_note = err_msg
        run.ended_at = now
        session.commit()

        logger.error("Digest delivery failed for user %s: %s", user_id, err_msg)
        return {"status": "delivery_failed", "sent": False, "error": str(last_error)}
