"""Command-line interface for job-digest-agent operations.

Dispatches subcommands via argparse and manages database sessions for each handler.
"""

import argparse
import getpass
from pathlib import Path
import re
import sys
import uuid
from typing import Any

from sqlalchemy import select

from jobagent.auth import run_oauth_flow, save_user_gmail_credentials
from jobagent.db.models import User
from jobagent.db.session import get_db_session
from jobagent.ingestor import ingest_user_emails


def handle_auth(args: argparse.Namespace) -> None:
    """Handle Gmail OAuth connection flow."""
    user_id = uuid.UUID(args.user_id)
    with get_db_session() as session:
        user = session.get(User, user_id)
        if not user:
            print(f"Error: User {user_id} not found in database.", file=sys.stderr)
            sys.exit(1)

        print(f"Starting Gmail OAuth flow for user {user.email} ({user.id})...")
        creds = run_oauth_flow()
        save_user_gmail_credentials(session, user.id, creds)
        print("Success! Gmail OAuth token encrypted and saved into connections table.")


def handle_ingest(args: argparse.Namespace) -> None:
    """Handle running Gmail Ingestor for a user."""
    user_id = uuid.UUID(args.user_id)
    with get_db_session() as session:
        user = session.get(User, user_id)
        if not user:
            print(f"Error: User {user_id} not found in database.", file=sys.stderr)
            sys.exit(1)

        print(f"Running ingestor for user {user.email} ({user.id})...")
        try:
            count = ingest_user_emails(session, user.id)
            print(f"Ingest complete. Saved {count} new email(s).")
        except Exception as e:
            print(f"Ingest failed: {e}", file=sys.stderr)
            sys.exit(1)


def handle_parse(args: argparse.Namespace) -> None:
    """Handle running Email Parser for a user."""
    from jobagent.parser.runner import process_unparsed_emails

    user_id = uuid.UUID(args.user_id)
    with get_db_session() as session:
        user = session.get(User, user_id)
        if not user:
            print(f"Error: User {user_id} not found in database.", file=sys.stderr)
            sys.exit(1)

        print(f"Parsing unparsed emails for user {user.email} ({user.id})...")
        try:
            stats = process_unparsed_emails(session, user.id)
            print("Parsing complete:")
            print(f"  - Parsed: {stats['parsed']}")
            print(f"  - Partial: {stats['partial']}")
            print(f"  - Failed: {stats['failed']}")
            print(f"  - Skipped: {stats['skipped']}")
            print(f"  - Total jobs found: {stats['jobs_found']}")
        except Exception as e:
            print(f"Parsing failed: {e}", file=sys.stderr)
            sys.exit(1)


def handle_normalize(args: argparse.Namespace) -> None:
    """Handle running Normalizer and Deduper for a user."""
    from jobagent.normalizer import process_unnormalized_jobs

    user_id = uuid.UUID(args.user_id)
    with get_db_session() as session:
        user = session.get(User, user_id)
        if not user:
            print(f"Error: User {user_id} not found in database.", file=sys.stderr)
            sys.exit(1)

        print(f"Normalizing and deduping jobs for user {user.email} ({user.id})...")
        try:
            stats = process_unnormalized_jobs(session, user.id)
            print("Normalization & deduplication complete:")
            print(f"  - Parsed jobs in: {stats['parsed_in']}")
            print(f"  - Unique jobs out: {stats['unique_jobs_out']}")
            print(f"  - Layer 1 merges (source + job_id): {stats['layer1_merges']}")
            print(f"  - Layer 2 merges (normalized key): {stats['layer2_merges']}")
            print(f"  - Fuzzy duplicates flagged: {stats['fuzzy_flagged']}")
            print(f"  - Reposts: {stats['reposts']}")
        except Exception as e:
            print(f"Normalization failed: {e}", file=sys.stderr)
            sys.exit(1)


def handle_profile(args: argparse.Namespace) -> None:
    """Handle loading and updating a user profile from a JSON file."""
    from jobagent.profile import load_profile_from_file, save_user_profile

    user_id = uuid.UUID(args.user_id)
    with get_db_session() as session:
        user = session.get(User, user_id)
        if not user:
            print(f"Error: User {user_id} not found in database.", file=sys.stderr)
            sys.exit(1)

        print(f"Loading profile from {args.file} for user {user.email} ({user.id})...")
        try:
            profile_data = load_profile_from_file(args.file)
            saved, created = save_user_profile(session, user.id, profile_data)
            if created:
                print(
                    f"Success! Saved new profile version {saved.version} (is_current={saved.is_current})."
                )
            else:
                print(
                    f"Profile is identical to current version {saved.version}. Nothing changed."
                )
        except Exception as e:
            print(f"Failed to load profile: {e}", file=sys.stderr)
            sys.exit(1)


def handle_score(args: argparse.Namespace) -> None:
    """Handle rule-based scoring of jobs for a user."""
    from jobagent.scorer import process_unscored_jobs

    user_id = uuid.UUID(args.user_id)
    with get_db_session() as session:
        user = session.get(User, user_id)
        if not user:
            print(f"Error: User {user_id} not found in database.", file=sys.stderr)
            sys.exit(1)

        print(f"Scoring jobs for user {user.email} ({user.id})...")
        try:
            stats = process_unscored_jobs(
                session, user.id, rescore_days=args.rescore_days
            )
            print("Scoring complete:")
            print(f"  - Candidates evaluated: {stats['candidate_jobs']}")
            print(f"  - Scored (at/above floor): {stats['scored']}")
            print(f"  - Filtered below floor: {stats['below_floor']}")
            print(f"  - Filtered by rules: {stats['filtered_by_rule']}")
            print(f"  - Skipped (already scored): {stats['skipped_already_evaluated']}")
        except Exception as e:
            print(f"Scoring failed: {e}", file=sys.stderr)
            sys.exit(1)


def handle_digest(args: argparse.Namespace) -> None:
    """Handle generating the daily Excel digest for a user."""
    from jobagent.excel import build_daily_digest

    user_id = uuid.UUID(args.user_id)
    with get_db_session() as session:
        user = session.get(User, user_id)
        if not user:
            print(f"Error: User {user_id} not found in database.", file=sys.stderr)
            sys.exit(1)

        print(f"Building daily Excel digest for user {user.email} ({user.id})...")
        try:
            digest = build_daily_digest(session, user.id)
            print("Digest workbook built successfully:")
            print(f"  - File path: {digest.file_path}")
            print(f"  - Jobs included: {digest.job_count}")
            print(f"  - Jobs filtered: {digest.filtered_count}")
            print(f"  - Top score: {digest.top_score}")
        except Exception as e:
            print(f"Digest generation failed: {e}", file=sys.stderr)
            sys.exit(1)


def handle_send(args: argparse.Namespace) -> None:
    """Handle delivering the daily digest email to a user."""
    from jobagent.sender import send_daily_digest

    user_id = uuid.UUID(args.user_id)
    with get_db_session() as session:
        user = session.get(User, user_id)
        if not user:
            print(f"Error: User {user_id} not found in database.", file=sys.stderr)
            sys.exit(1)

        print(f"Sending daily digest email to {user.email} ({user.id})...")
        try:
            result = send_daily_digest(session, user.id)
            if result.get("sent"):
                print(
                    f"Success! Digest email sent with {result.get('jobs_sent', 0)} jobs."
                )
            elif result.get("status") == "already_sent":
                print("Notice: Digest for today's run has already been sent.")
            elif result.get("status") == "skipped_empty":
                print("Notice: Skipped sending empty day email per user settings.")
            else:
                print(f"Delivery failed: {result.get('error')}", file=sys.stderr)
                sys.exit(1)
        except Exception as e:
            print(f"Send failed: {e}", file=sys.stderr)
            sys.exit(1)


def handle_llm_check(args: argparse.Namespace) -> None:
    """Handle LLM provider health check for a user."""
    from jobagent.llm import health_check

    user_id = uuid.UUID(args.user_id)
    with get_db_session() as session:
        user = session.get(User, user_id)
        if not user:
            print(f"Error: User {user_id} not found in database.", file=sys.stderr)
            sys.exit(1)

        check_fallback = getattr(args, "fallback", False) is True
        if check_fallback:
            provider_name = (
                user.settings.fallback_llm_provider
                if user.settings and user.settings.fallback_llm_provider
                else None
            )
            model_name = (
                user.settings.fallback_llm_model
                if user.settings and user.settings.fallback_llm_model
                else None
            )
            if not provider_name:
                print("No fallback provider configured for user.", file=sys.stderr)
                sys.exit(1)
        else:
            provider_name = (
                user.settings.llm_provider
                if user.settings and user.settings.llm_provider
                else "ollama"
            )
            model_name = (
                user.settings.llm_model
                if user.settings and user.settings.llm_model
                else "qwen2.5:7b"
            )

        target_label = "fallback LLM" if check_fallback else "LLM"
        print(
            f"Running {target_label} health check for user {user.email} ({user.id})..."
        )
        print(f"  - Provider: {provider_name}")
        print(f"  - Model:    {model_name}")

        health = health_check(user, session, check_fallback=check_fallback)
        print(f"  - Status:   {health.status}")
        if health.latency_ms is not None:
            print(f"  - Latency:  {health.latency_ms} ms")
        print(f"  - Message:  {health.message}")

        if not health.healthy:
            sys.exit(1)


def handle_set_llm_key(args: argparse.Namespace) -> None:
    """Handle securely storing an LLM API key via hidden prompt."""
    from jobagent.llm import save_gemini_api_key

    user_id = uuid.UUID(args.user_id)
    provider = getattr(args, "provider", "gemini").lower()
    if provider != "gemini":
        print(
            f"Error: API key storage only applicable for 'gemini', not '{provider}'.",
            file=sys.stderr,
        )
        sys.exit(1)

    with get_db_session() as session:
        user = session.get(User, user_id)
        if not user:
            print(f"Error: User {user_id} not found in database.", file=sys.stderr)
            sys.exit(1)

        raw_key = getpass.getpass(prompt="Enter Gemini API key (hidden): ")
        if not raw_key or not raw_key.strip():
            print("Error: API key cannot be empty.", file=sys.stderr)
            sys.exit(1)

        save_gemini_api_key(session, user.id, raw_key.strip())
        print("Success! Gemini API key encrypted and saved to connections table.")


def handle_set_llm_settings(args: argparse.Namespace) -> None:
    """Handle updating user LLM provider, model, and fallback settings."""
    from jobagent.llm.interface import SUPPORTED_PROVIDERS

    user_id = uuid.UUID(args.user_id)
    with get_db_session() as session:
        user = session.get(User, user_id)
        if not user:
            print(f"Error: User {user_id} not found in database.", file=sys.stderr)
            sys.exit(1)

        settings = user.settings
        if not settings:
            print(
                f"Error: User settings not initialized for user {user_id}.",
                file=sys.stderr,
            )
            sys.exit(1)

        # Validate primary provider
        if args.provider is not None:
            p_val = args.provider.lower().strip()
            if p_val not in SUPPORTED_PROVIDERS:
                print(
                    f"Error: Unsupported provider '{args.provider}'. Must be one of: {sorted(SUPPORTED_PROVIDERS)}",
                    file=sys.stderr,
                )
                sys.exit(1)
            settings.llm_provider = p_val

        # Update primary model
        if args.model is not None:
            settings.llm_model = args.model.strip()

        # Validate fallback provider
        if args.fallback_provider is not None:
            fb_val = args.fallback_provider.lower().strip()
            if fb_val in ("none", "", "null"):
                settings.fallback_llm_provider = None
                settings.fallback_llm_model = None
            elif fb_val not in SUPPORTED_PROVIDERS:
                print(
                    f"Error: Unsupported fallback provider '{args.fallback_provider}'. Must be one of: {sorted(SUPPORTED_PROVIDERS)} or 'none'",
                    file=sys.stderr,
                )
                sys.exit(1)
            else:
                settings.fallback_llm_provider = fb_val

        # Update fallback model
        if args.fallback_model is not None:
            if settings.fallback_llm_provider is not None:
                settings.fallback_llm_model = args.fallback_model.strip()

        session.commit()
        print("LLM settings updated successfully:")
        print(f"  - Primary Provider:  {settings.llm_provider}")
        print(f"  - Primary Model:     {settings.llm_model}")
        print(f"  - Fallback Provider: {settings.fallback_llm_provider or 'none'}")
        print(f"  - Fallback Model:    {settings.fallback_llm_model or 'none'}")


def handle_confirm_profile(args: argparse.Namespace) -> None:
    """Handle validating and confirming profile_draft.json into an active profile version."""
    from jobagent.resume import confirm_profile_from_draft

    user_id = uuid.UUID(args.user_id)
    raw_draft = getattr(args, "file", "profile_draft.json")
    draft_file = (
        str(raw_draft) if isinstance(raw_draft, (str, Path)) else "profile_draft.json"
    )

    with get_db_session() as session:
        user = session.get(User, user_id)
        if not user:
            print(f"Error: User {user_id} not found in database.", file=sys.stderr)
            sys.exit(1)

        try:
            profile, is_new, eligible_count = confirm_profile_from_draft(
                session, user_id, draft_path=draft_file
            )
            if is_new:
                print(
                    f"Success! Profile confirmed and updated to version {profile.version} (source: {profile.source})."
                )
                print(
                    f"Unsent jobs from the last 14 days eligible for rescoring: {eligible_count}."
                )
                print(
                    "Note: Scoring is not run automatically. Run 'python -m jobagent.cli score' to score them."
                )
            else:
                print(
                    f"Profile is identical to current version {profile.version}. Nothing changed."
                )
        except Exception as e:
            print(f"Failed to confirm profile draft: {e}", file=sys.stderr)
            sys.exit(1)


def handle_onboard(
    args: argparse.Namespace, provider_override: Any | None = None
) -> None:
    """Handle interactive or stepped onboarding workflow."""
    from pathlib import Path

    from jobagent.llm import health_check, run_task
    from jobagent.llm.keys import load_gemini_api_key
    from jobagent.llm.tasks.parse_resume import MAX_RESUME_TEXT_CHARS, ParseResumeInput
    from jobagent.resume import (
        check_onboarding_readiness,
        extract_text_from_pdf,
        save_resume_file,
        write_profile_draft,
    )

    user_id = uuid.UUID(args.user_id)
    with get_db_session() as session:
        user = session.get(User, user_id)
        if not user:
            print(f"Error: User {user_id} not found in database.", file=sys.stderr)
            sys.exit(1)

        print(f"=== Onboarding Workflow for {user.email} ({user.id}) ===")

        # Readiness-only flag
        if getattr(args, "readiness_only", False):
            readiness = check_onboarding_readiness(session, user_id)
            print("\nReadiness Check Summary:")
            print(
                f"  - Current Confirmed Profile: {'YES' if readiness['current_profile'] else 'NO'}"
            )
            print(
                f"  - Target Title Terms:        {'YES' if readiness['has_target_terms'] else 'NO'} ({readiness['target_terms_count']} terms)"
            )
            print(
                f"  - Gmail Connected:           {'YES' if readiness['gmail_connected'] else 'NO'}"
            )
            print(
                f"  - LLM Health Check:          {'YES' if readiness['llm_healthy'] else 'NO'} ({readiness['llm_provider']}/{readiness['llm_model']})"
            )
            print(
                f"  - Recipient Email:           {'YES' if readiness['has_recipient_email'] else 'NO'} ({readiness['recipient_email']})"
            )
            print(
                f"  => Ready to Activate:        {'YES' if readiness['ready'] else 'NO'}"
            )
            return

        # 1. Provider & Model
        provider = (
            user.settings.llm_provider
            if user.settings and user.settings.llm_provider
            else "ollama"
        )
        model = (
            user.settings.llm_model
            if user.settings and user.settings.llm_model
            else "qwen2.5:7b"
        )
        print(f"Step 1: LLM configuration ({provider} / {model})")

        if provider == "gemini":
            key = load_gemini_api_key(session, user_id)
            if not key:
                print(
                    "Notice: Gemini API key is not configured. Run 'set-llm-key' to store it.",
                    file=sys.stderr,
                )
                sys.exit(1)

        # 2. Health check
        print("Step 2: Checking LLM provider health...")
        health = health_check(user, session, provider_override=provider_override)
        if not health.healthy:
            print(f"Error: LLM health check failed: {health.message}", file=sys.stderr)
            sys.exit(1)
        print(f"  - Health check passed: {health.message}")

        # 3. Resume File
        resume_arg = getattr(args, "resume_file", None)
        if not resume_arg:
            print(
                "Notice: No resume file supplied. Please provide one with --resume-file <path_to_pdf>."
            )
            readiness = check_onboarding_readiness(session, user_id)
            print(f"Readiness check: Ready = {readiness['ready']}")
            return

        resume_path = Path(resume_arg)
        if not resume_path.exists():
            print(f"Error: Resume file not found at {resume_path}", file=sys.stderr)
            sys.exit(1)

        print(f"Step 3: Storing and extracting text from {resume_path.name}...")
        resume_record, is_new_file = save_resume_file(
            session=session,
            user_id=user_id,
            file_path_or_bytes=resume_path,
            original_name=resume_path.name,
        )
        if is_new_file:
            print(
                f"  - Resume copied to DATA_DIR and recorded (ID: {resume_record.id})."
            )
        else:
            print(
                f"  - Resume recognized by hash (ID: {resume_record.id}); skipping re-upload."
            )

        text = extract_text_from_pdf(resume_record.file_path)
        if not text or not text.strip():
            print(
                "The provided PDF does not contain extractable text (it appears to be a scanned image).\n"
                "Please provide a text-based PDF or use the manual profile method (python -m jobagent.cli profile --file ...)."
            )
            return

        if len(text) > MAX_RESUME_TEXT_CHARS:
            print(
                f"Notice: Resume text ({len(text)} chars) exceeded limit and was trimmed to {MAX_RESUME_TEXT_CHARS} characters."
            )

        # 4. Hosted provider warning and confirmation
        if provider != "ollama":
            confirm_hosted = getattr(args, "confirm_hosted", False)
            if not confirm_hosted:
                print(
                    f"\nWARNING: You are using hosted provider '{provider}'. "
                    "Your resume text will be transmitted to external servers for parsing."
                )
                try:
                    resp = (
                        input(
                            "Proceed with sending resume text to hosted provider? [y/N]: "
                        )
                        .strip()
                        .lower()
                    )
                except Exception:
                    resp = "n"
                if resp not in ("y", "yes"):
                    print("Aborted by user.")
                    return

        # 5. LLM parse_resume
        print("Step 4: Parsing resume with LLM...")
        try:
            parse_input = ParseResumeInput(resume_text=text)
            result = run_task(
                "parse_resume",
                parse_input,
                user,
                session,
                provider_override=provider_override,
            )
        except Exception as e:
            print(f"Error: Resume parsing failed: {e}", file=sys.stderr)
            print(
                "Suggestion: Try another LLM model/provider, or create profile using 'python -m jobagent.cli profile --file profile.json'."
            )
            sys.exit(1)

        # 6. Draft written
        raw_draft_file = getattr(args, "draft_file", "profile_draft.json")
        draft_file = (
            str(raw_draft_file)
            if isinstance(raw_draft_file, (str, Path))
            else "profile_draft.json"
        )
        draft = write_profile_draft(
            session=session,
            user_id=user_id,
            resume_file=resume_record,
            parsed_result=result.data,
            draft_path=draft_file,
        )
        print(f"Profile draft written successfully to {draft_file}.")
        print("Please review and edit the draft as needed, then confirm with:")
        print(
            f"  python -m jobagent.cli confirm-profile --user-id {user.id} --file {draft_file}"
        )


def handle_dispatch(args: argparse.Namespace) -> None:
    """Handle running the automated pipeline dispatcher."""
    from jobagent.dispatcher import dispatch_all_active_users
    from jobagent.logging_config import configure_logging

    configure_logging()
    user_email = getattr(args, "user_email", None)
    results = dispatch_all_active_users(user_email=user_email)
    if not results:
        print("No active users found or due for dispatch.")


def handle_set_run_time(args: argparse.Namespace) -> None:
    """Handle setting or clearing user's daily run time."""
    from jobagent.db.models import User

    email = args.email.strip()
    with get_db_session() as session:
        user = session.scalar(select(User).where(User.email == email))
        if not user:
            print(f"Error: User with email '{email}' not found.", file=sys.stderr)
            sys.exit(1)

        if getattr(args, "clear", False):
            user.run_time = None
            session.commit()
            print(
                f"Cleared daily run time for user {email}. User is now due at any time."
            )
            return

        run_time_val = getattr(args, "time", None)
        if not run_time_val or not re.match(
            r"^([01]\d|2[0-3]):[0-5]\d$", run_time_val.strip()
        ):
            print(
                "Error: Run time must be in 24-hour format HH:MM (00:00 to 23:59), or use --clear.",
                file=sys.stderr,
            )
            sys.exit(1)

        user.run_time = run_time_val.strip()
        session.commit()
        print(
            f"Updated daily run time for user {email} to {user.run_time} (local machine time)."
        )


def handle_activate_user(args: argparse.Namespace) -> None:
    """Handle activating a user after running onboarding readiness check."""
    from jobagent.db.models import User
    from jobagent.resume import check_onboarding_readiness

    email = args.email.strip()
    with get_db_session() as session:
        user = session.scalar(select(User).where(User.email == email))
        if not user:
            print(f"Error: User with email '{email}' not found.", file=sys.stderr)
            sys.exit(1)

        readiness = check_onboarding_readiness(session, user.id)
        if not readiness["ready"]:
            print(
                f"Cannot activate user {email}. The following readiness checks failed:"
            )
            if not readiness["current_profile"]:
                print(
                    "  [X] Confirmed Profile: missing (run 'profile' or 'onboard' and confirm)"
                )
            if not readiness["has_target_terms"]:
                print("  [X] Target Title Terms: 0 terms found in profile")
            if not readiness["gmail_connected"]:
                print("  [X] Gmail Account: not connected (run 'auth' to connect)")
            if not readiness["llm_healthy"]:
                print(
                    f"  [X] LLM Health Check: failed ({readiness.get('llm_message', 'unreachable')})"
                )
            if not readiness["has_recipient_email"]:
                print("  [X] Recipient Email: missing")
            sys.exit(1)

        user.status = "active"
        session.commit()
        print(
            f"Success: User {email} is now ACTIVE and will be included in daily dispatch runs."
        )


def handle_deactivate_user(args: argparse.Namespace) -> None:
    """Handle deactivating a user."""
    from jobagent.db.models import User

    email = args.email.strip()
    with get_db_session() as session:
        user = session.scalar(select(User).where(User.email == email))
        if not user:
            print(f"Error: User with email '{email}' not found.", file=sys.stderr)
            sys.exit(1)

        user.status = "inactive"
        session.commit()
        print(f"User {email} is now INACTIVE. Dispatch runs will skip this user.")


def handle_history(args: argparse.Namespace) -> None:
    """Handle printing run history and needs_reauth state for a user."""
    from jobagent.db.models import Run, User

    email = args.email.strip()
    days = getattr(args, "days", 7) or 7

    with get_db_session() as session:
        user = session.scalar(select(User).where(User.email == email))
        if not user:
            print(f"Error: User with email '{email}' not found.", file=sys.stderr)
            sys.exit(1)

        print(f"=== Run History for {user.email} (Status: {user.status}) ===")
        reauth_display = "YES - ATTENTION REQUIRED" if user.needs_reauth else "No"
        print(f"Needs Re-auth: {reauth_display}")
        print(f"Configured Run Time: {user.run_time or 'None (any time)'}\n")

        runs = session.scalars(
            select(Run)
            .where(Run.user_id == user.id)
            .order_by(Run.run_date.desc(), Run.started_at.desc())
            .limit(days)
        ).all()

        if not runs:
            print(f"No runs recorded for user {user.email}.")
            return

        header = f"{'Date':<12} | {'Status':<16} | {'Attempts':<8} | {'Last Step':<18} | {'Read':<5} | {'Found':<5} | {'Sent':<5} | {'Note'}"
        print(header)
        print("-" * len(header))
        for r in runs:
            note = r.error_note or ""
            if "re-auth" in note.lower() or "auth" in (r.current_step or "").lower():
                note = f"[NEEDS RE-AUTH] {note}"
            print(
                f"{r.run_date!s:<12} | {r.status:<16} | {r.attempts:<8} | {r.current_step or ''!s:<18} | {r.emails_read:<5} | {r.jobs_found:<5} | {r.jobs_sent:<5} | {note}"
            )


def handle_fetch(args: argparse.Namespace) -> None:
    """Handle running Job Detail Fetcher for a user."""
    from jobagent.fetcher.runner import process_unfetched_jobs

    user_id = uuid.UUID(args.user_id)
    with get_db_session() as session:
        user = session.get(User, user_id)
        if not user:
            print(f"Error: User {user_id} not found in database.", file=sys.stderr)
            sys.exit(1)

        print(f"Fetching job details for user {user.email} ({user.id})...")
        try:
            stats = process_unfetched_jobs(session, user.id)
            print("Job detail fetching complete:")
            print(f"  - Candidates found: {stats['candidate_jobs']}")
            print(f"  - Skipped by pre-filter: {stats['skipped_prefilter']}")
            print(f"  - Details fetched: {stats['fetched']}")
            print(f"  - Details unavailable: {stats['unavailable']}")
            print(f"  - Details expired: {stats['expired']}")
            print(f"  - Leftovers (cap reached): {stats['leftovers']}")
        except Exception as e:
            print(f"Fetching failed: {e}", file=sys.stderr)
            sys.exit(1)


def _get_user_by_email_or_exit(session, email: str) -> User:
    """Resolve User by email or exit with error."""
    user = session.scalar(select(User).where(User.email == email.strip()))
    if not user:
        print(f"Error: User '{email}' not found in database.", file=sys.stderr)
        sys.exit(1)
    return user


def handle_answers_init(args: argparse.Namespace) -> None:
    """Interactive starter-set walkthrough for answers bank (Phase 6A)."""
    from jobagent.prefill.answers import run_answers_init

    with get_db_session() as session:
        user = _get_user_by_email_or_exit(session, args.user_email)
        stats = run_answers_init(session, user.id)
        print(
            f"Answers init complete: {stats['saved']} saved, "
            f"{stats['kept']} kept, {stats['skipped']} skipped."
        )


def handle_answers_set(args: argparse.Namespace) -> None:
    """Add or update an answers bank entry (Phase 6A)."""
    from jobagent.prefill.answers import get_country_warning_message, upsert_answer
    from jobagent.prefill.sensitive import find_country_dependent_terms

    patterns = [p.strip() for p in args.patterns.split(",") if p.strip()]
    matched_terms = find_country_dependent_terms(patterns)
    if matched_terms and not args.yes:
        print(get_country_warning_message(matched_terms))
        confirm = input("Do you still want to save this answer? [y/N]: ").strip().lower()
        if confirm not in ("y", "yes"):
            print("Cancelled.")
            return

    with get_db_session() as session:
        user = _get_user_by_email_or_exit(session, args.user_email)
        try:
            entry = upsert_answer(
                session=session,
                user_id=user.id,
                key=args.key,
                question_patterns=patterns,
                answer=args.answer,
                category=args.category,
                source="user",
            )
            print(f"Saved answer '{entry.key}' (category={entry.category}).")
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)


def handle_answers_list(args: argparse.Namespace) -> None:
    """List all stored answers grouped by category (Phase 6A)."""
    from jobagent.prefill.answers import list_answers

    with get_db_session() as session:
        user = _get_user_by_email_or_exit(session, args.user_email)
        grouped = list_answers(session, user.id)
        for cat in ("standard", "sensitive"):
            rows = grouped.get(cat, [])
            print(f"\n[{cat.upper()}] ({len(rows)})")
            if not rows:
                print("  (none)")
                continue
            for r in rows:
                pats = ", ".join(r.question_patterns or [])
                print(f"  - {r.key}: {r.answer}  (patterns: {pats}) [{r.source}]")


def handle_answers_delete(args: argparse.Namespace) -> None:
    """Delete an entry from the answers bank (Phase 6A)."""
    from jobagent.prefill.answers import delete_answer

    with get_db_session() as session:
        user = _get_user_by_email_or_exit(session, args.user_email)
        deleted = delete_answer(session, user.id, args.key)
        if deleted:
            print(f"Deleted answer '{args.key}'.")
        else:
            print(f"Answer '{args.key}' not found.", file=sys.stderr)
            sys.exit(1)


def handle_list_jobs(args: argparse.Namespace) -> None:
    """List recent scored jobs with id, title, company, score, platform, and application status."""
    from jobagent.prefill.tracking import list_recent_jobs

    with get_db_session() as session:
        user = _get_user_by_email_or_exit(session, args.user_email)
        items = list_recent_jobs(
            session, user.id, limit=args.limit, platform=args.platform
        )
        if not items:
            print("No matching jobs found.")
            return
        print(
            f"{'JOB ID':<38} {'SCORE':<6} {'PLATFORM':<16} {'APP STATUS':<16} {'COMPANY'} - {'TITLE'}"
        )
        print("-" * 110)
        for item in items:
            score_str = str(item.score) if item.score is not None else "-"
            print(
                f"{str(item.job_id):<38} {score_str:<6} {item.platform:<16} "
                f"{item.application_status:<16} {item.company} - {item.title}"
            )


def handle_mark(args: argparse.Namespace) -> None:
    """Set application status (applied, interview, rejected) by job id."""
    from jobagent.prefill.tracking import mark_application

    try:
        job_id = uuid.UUID(args.job_id)
    except ValueError:
        print(f"Error: Invalid job UUID '{args.job_id}'.", file=sys.stderr)
        sys.exit(1)

    with get_db_session() as session:
        user = _get_user_by_email_or_exit(session, args.user_email)
        try:
            app = mark_application(
                session=session,
                user_id=user.id,
                job_id=job_id,
                status=args.status,
                notes=args.note,
            )
            print(f"Marked job {app.job_id} as '{app.status}'.")
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)


def handle_cheat_sheet(args: argparse.Namespace) -> None:
    """Generate a self-contained HTML cheat sheet for a job and open it in the browser."""
    from jobagent.db.models import Job
    from jobagent.prefill.cheat_sheet import generate_cheat_sheet
    from jobagent.prefill.tracking import lookup_job_by_link

    if not args.job_id and not args.link:
        print("Error: Provide either --job-id or --link.", file=sys.stderr)
        sys.exit(1)

    with get_db_session() as session:
        user = _get_user_by_email_or_exit(session, args.user_email)
        job = None
        apply_link = args.link

        if args.job_id:
            try:
                jid = uuid.UUID(args.job_id)
            except ValueError:
                print(f"Error: Invalid job UUID '{args.job_id}'.", file=sys.stderr)
                sys.exit(1)
            job = session.scalar(
                select(Job).where(Job.id == jid, Job.user_id == user.id)
            )
            if not job:
                print(f"Error: Job {jid} not found for user {user.email}.", file=sys.stderr)
                sys.exit(1)
        elif args.link:
            job = lookup_job_by_link(session, user.id, args.link)
            if not job:
                print(f"No job in the database matched link: {args.link}")
                if not args.no_track:
                    confirm = (
                        input("Continue generating cheat sheet without tracking? [y/N]: ")
                        .strip()
                        .lower()
                    )
                    if confirm not in ("y", "yes"):
                        print("Cancelled.")
                        return

        out_path = generate_cheat_sheet(
            session=session,
            user_id=user.id,
            job=job,
            apply_link=apply_link,
            open_browser=not args.no_open,
        )
        print(f"Cheat sheet saved to: {out_path}")


def handle_prefill_llm_demo(args: argparse.Namespace) -> None:
    """Developer command: run map_fields and draft_answer on made-up sample data using user's LLM provider."""
    from jobagent.llm.interface import run_task
    from jobagent.llm.tasks.draft_answer import DraftAnswerInput
    from jobagent.llm.tasks.map_fields import (
        CandidateKeyInput,
        MapFieldItemInput,
        MapFieldsInput,
    )

    with get_db_session() as session:
        user = _get_user_by_email_or_exit(session, args.user_email)

        sample_map_input = MapFieldsInput(
            fields=[
                MapFieldItemInput(
                    field_id="f1",
                    label="Personal Website / Blog",
                    field_type="url",
                    required=False,
                ),
                MapFieldItemInput(
                    field_id="f2",
                    label="How soon can you join?",
                    field_type="text",
                    required=True,
                ),
                MapFieldItemInput(
                    field_id="f3",
                    label="Favorite programming language",
                    field_type="text",
                    required=False,
                ),
            ],
            candidates=[
                CandidateKeyInput(
                    key="portfolio_url",
                    patterns=["portfolio", "website", "personal website"],
                ),
                CandidateKeyInput(
                    key="notice_period",
                    patterns=["notice period", "availability", "earliest start date"],
                ),
                CandidateKeyInput(
                    key="linkedin_url",
                    patterns=["linkedin", "linkedin url"],
                ),
            ],
        )

        print("Running map_fields on made-up sample fields...")
        map_res = run_task("map_fields", sample_map_input, user, session)
        print(f"Provider: {map_res.provider} ({map_res.model}), latency: {map_res.latency_ms}ms")
        print(f"  Accepted (high confidence): {map_res.data.accepted}")
        print(f"  Low confidence / unmapped:  {map_res.data.low_confidence}")

        sample_draft_input = DraftAnswerInput(
            question_label="Why are you interested in joining Acme Labs as a Backend Engineer?",
            max_length=500,
            skills=["Python", "PostgreSQL", "FastAPI", "Docker"],
            experience_entries=[
                {
                    "company": "Northwind Tech",
                    "role": "Backend Engineer",
                    "dates": "2022-2025",
                    "summary": "Built high-throughput Python APIs and PostgreSQL data pipelines.",
                }
            ],
            education=[{"degree": "B.S. Computer Science", "institution": "State University"}],
            projects=[{"name": "Job Digest Agent", "summary": "Automated job ingestion and scoring pipeline."}],
            job_title="Backend Engineer",
            job_company="Acme Labs",
            job_description="Looking for a Python backend engineer experienced with PostgreSQL and APIs.",
        )

        print("\nRunning draft_answer on made-up sample question...")
        draft_res = run_task("draft_answer", sample_draft_input, user, session)
        print(f"Provider: {draft_res.provider} ({draft_res.model}), latency: {draft_res.latency_ms}ms")
        print(f"  Draft:\n  {draft_res.data.draft}")


def _get_adapter_for_platform(platform: str):
    from jobagent.prefill.adapters.greenhouse import GreenhouseAdapter
    from jobagent.prefill.adapters.lever import LeverAdapter

    p = (platform or "").strip().lower()
    if p == "greenhouse":
        return GreenhouseAdapter()
    if p == "lever":
        return LeverAdapter()
    raise ValueError(f"Unsupported platform '{platform}'.")


def handle_snapshot_form(args: argparse.Namespace) -> None:
    """Developer command: open form logged out and save rendered HTML fixture."""
    from pathlib import Path
    from playwright.sync_api import sync_playwright

    out_dir = Path("tests/fixtures/forms") / args.platform.lower()
    out_dir.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", args.url).strip("_")[:60]
    out_path = out_dir / f"{slug}.html"

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False)
        context = browser.new_context(accept_downloads=False)
        page = context.new_page()
        page.goto(args.url, wait_until="networkidle")
        html = page.content()
        out_path.write_text(html, encoding="utf-8")
        context.close()
        browser.close()

    print(f"Saved rendered HTML snapshot to: {out_path}")


def handle_read_form(args: argparse.Namespace) -> None:
    """Developer command: open form in visible browser, print parsed fields, wait for user."""
    from jobagent.prefill.facade import BrowserFacade

    adapter = _get_adapter_for_platform(args.platform)
    with BrowserFacade(adapter=adapter) as facade:
        blocker, note = facade.open_form(args.url)
        if blocker != "none":
            print(f"Blocker detected: {blocker} ({note})")
            facade.wait_for_user()
            return
        fields = facade.read_fields()
        print(f"Found {len(fields)} fields:")
        for f in fields:
            req = "*" if f.required else ""
            opts = f" options={f.option_labels}" if f.option_labels else ""
            sec = f" [section: {f.section_heading}]" if f.section_heading else ""
            print(f"  - {f.field_id}: '{f.label}'{req} ({f.field_type}){sec}{opts}")
        facade.wait_for_user()


def handle_fill_demo(args: argparse.Namespace) -> None:
    """Developer command: deterministically fill bank-matched fields & resume, never submits."""
    from jobagent.db.models import ResumeFile
    from jobagent.prefill.answers import list_answers
    from jobagent.prefill.facade import BrowserFacade
    from jobagent.prefill.matching import match_answer, match_option

    adapter = _get_adapter_for_platform(args.platform)
    with get_db_session() as session:
        user = _get_user_by_email_or_exit(session, args.user_email)
        grouped = list_answers(session, user.id)
        all_entries = grouped.get("standard", []) + grouped.get("sensitive", [])
        resume = session.scalar(
            select(ResumeFile).where(
                ResumeFile.user_id == user.id, ResumeFile.is_current.is_(True)
            )
        )
        resume_path = resume.file_path if resume else None

    with BrowserFacade(adapter=adapter) as facade:
        blocker, note = facade.open_form(args.url)
        if blocker != "none":
            print(f"Blocker detected: {blocker} ({note})")
            facade.wait_for_user()
            return
        fields = facade.read_fields()
        for f in fields:
            if f.field_type == "file" and f.is_resume_input and resume_path:
                res = facade.upload_resume(f, resume_path)
                print(f"  [resume] {f.label}: {'OK' if res.success else res.error}")
                continue
            if f.field_type in ("file", "unsupported") or f.current_value:
                continue
            m = match_answer(f.label, all_entries)
            if m.status != "matched" or not m.entry:
                continue
            val = m.entry.answer
            if f.field_type in ("select", "radio") and f.option_labels:
                om = match_option(val, f.option_labels)
                if om.status != "matched" or not om.option:
                    continue
                val = om.option
            res = facade.fill_field(f, val)
            print(f"  [bank_exact] {f.label}: {'OK' if res.success else res.error}")
        facade.wait_for_user()


def handle_prefill(args: argparse.Namespace) -> None:
    """Run the LangGraph Prefill Agent for one job in a visible browser (never submits)."""
    from jobagent.db.models import Job
    from jobagent.fetcher.platform import detect_platform
    from jobagent.prefill.agent import run_prefill_graph
    from jobagent.prefill.tracking import lookup_job_by_link

    if not args.job_id and not args.link:
        print("Error: Provide either --job-id or --link.", file=sys.stderr)
        sys.exit(1)

    with get_db_session() as session:
        user = _get_user_by_email_or_exit(session, args.user_email)
        job = None
        apply_link = args.link
        platform_override = None

        if args.job_id:
            try:
                jid = uuid.UUID(args.job_id)
            except ValueError:
                print(f"Error: Invalid job UUID '{args.job_id}'.", file=sys.stderr)
                sys.exit(1)
            job = session.scalar(
                select(Job).where(Job.id == jid, Job.user_id == user.id)
            )
            if not job:
                print(f"Error: Job {jid} not found for user {user.email}.", file=sys.stderr)
                sys.exit(1)
        elif args.link:
            job = lookup_job_by_link(session, user.id, args.link)
            if not job:
                if not args.no_track:
                    print(
                        f"Error: No job in database matched link '{args.link}'. "
                        "Re-run with --no-track to prefill without tracking.",
                        file=sys.stderr,
                    )
                    sys.exit(1)
                platform_override = detect_platform(args.link)

        run_prefill_graph(
            session=session,
            user=user,
            job=job,
            apply_link=apply_link,
            platform_override=platform_override,
            interactive=True,
        )


def add_user_selector_args(
    subparser: argparse.ArgumentParser,
    *,
    allow_email_alias: bool = False,
    positional_email: bool = False,
    required: bool = True,
) -> None:
    """Add mutually exclusive --user-id / --user-email arguments to a subparser."""
    if positional_email:
        subparser.add_argument(
            "email",
            nargs="?",
            help="User email address (positional; or pass --user-email / --user-id)",
        )
        group = subparser.add_mutually_exclusive_group(required=False)
        group.add_argument("--user-id", dest="user_id", help="User UUID")
        group.add_argument("--user-email", dest="user_email", help="User email address")
        return

    group = subparser.add_mutually_exclusive_group(required=required)
    group.add_argument("--user-id", dest="user_id", help="User UUID")
    if allow_email_alias:
        group.add_argument(
            "--user-email",
            "--email",
            dest="user_email",
            help="User email address",
        )
    else:
        group.add_argument("--user-email", dest="user_email", help="User email address")


def resolve_user_from_args(session: Any, args: argparse.Namespace) -> User:
    """Resolve User from parsed CLI args (either --user-id or --user-email/email), or exit cleanly."""
    from jobagent.users import resolve_user

    uid = getattr(args, "user_id", None)
    email_val = getattr(args, "user_email", None) or getattr(args, "email", None)
    try:
        return resolve_user(session, user_id=uid, user_email=email_val)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


def handle_create_user(args: argparse.Namespace) -> None:
    """Create a user (status='incomplete') and default user_settings row."""
    from jobagent.users import create_user_with_settings

    with get_db_session() as session:
        try:
            user, created = create_user_with_settings(session, args.email)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)

        if created:
            print(f"Created user: {user.email} (id={user.id}, status={user.status})")
        else:
            print(f"User already exists: {user.email} (id={user.id}, status={user.status})")


def handle_list_users(args: argparse.Namespace) -> None:
    """List all users with id, email, status, needs_reauth, and run_time."""
    from jobagent.users import list_all_users

    with get_db_session() as session:
        users = list_all_users(session)
        if not users:
            print("No users found.")
            return
        print(f"{'USER ID':<38} {'EMAIL':<30} {'STATUS':<12} {'REAUTH':<8} {'RUN TIME'}")
        print("-" * 102)
        for u in users:
            reauth_str = "YES" if u.needs_reauth else "no"
            rt_str = u.run_time or "-"
            print(f"{str(u.id):<38} {u.email:<30} {u.status:<12} {reauth_str:<8} {rt_str}")


_NON_USER_COMMANDS = {"create-user", "list-users", "snapshot-form", "read-form"}


def build_parser() -> argparse.ArgumentParser:
    """Build and return the main CLI argparse parser."""
    parser = argparse.ArgumentParser(description="Job Digest Agent CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # Subcommand: create-user
    create_user_parser = subparsers.add_parser(
        "create-user",
        help="Create a new user (status='incomplete') and default settings row",
    )
    create_user_parser.add_argument("--email", required=True, help="User email address")
    create_user_parser.set_defaults(func=handle_create_user)

    # Subcommand: list-users
    list_users_parser = subparsers.add_parser(
        "list-users",
        help="List all users with id, email, status, needs_reauth, and run_time",
    )
    list_users_parser.set_defaults(func=handle_list_users)

    # Subcommand: auth
    auth_parser = subparsers.add_parser(
        "auth", help="Connect user Gmail account via OAuth"
    )
    add_user_selector_args(auth_parser)
    auth_parser.set_defaults(func=handle_auth)

    # Subcommand: ingest
    ingest_parser = subparsers.add_parser(
        "ingest", help="Ingest job alert emails from Gmail"
    )
    add_user_selector_args(ingest_parser)
    ingest_parser.set_defaults(func=handle_ingest)

    # Subcommand: parse
    parse_parser = subparsers.add_parser(
        "parse", help="Parse unparsed emails into job records"
    )
    add_user_selector_args(parse_parser)
    parse_parser.set_defaults(func=handle_parse)

    # Subcommand: normalize
    normalize_parser = subparsers.add_parser(
        "normalize", help="Normalize and deduplicate parsed jobs"
    )
    add_user_selector_args(normalize_parser)
    normalize_parser.set_defaults(func=handle_normalize)

    # Subcommand: fetch
    fetch_parser = subparsers.add_parser(
        "fetch", help="Fetch full job descriptions and application links"
    )
    add_user_selector_args(fetch_parser)
    fetch_parser.set_defaults(func=handle_fetch)

    # Subcommand: profile
    profile_parser = subparsers.add_parser(
        "profile", help="Load or update user profile from a JSON file"
    )
    add_user_selector_args(profile_parser)
    profile_parser.add_argument(
        "--file", required=True, help="Path to profile JSON file"
    )
    profile_parser.set_defaults(func=handle_profile)

    # Subcommand: score
    score_parser = subparsers.add_parser(
        "score", help="Score detailed jobs against current profile"
    )
    add_user_selector_args(score_parser)
    score_parser.add_argument(
        "--rescore-days",
        type=int,
        default=None,
        help="Optional days lookback to re-evaluate unsent jobs",
    )
    score_parser.set_defaults(func=handle_score)

    # Subcommand: digest
    digest_parser = subparsers.add_parser(
        "digest", help="Build daily Excel digest workbook"
    )
    add_user_selector_args(digest_parser)
    digest_parser.set_defaults(func=handle_digest)

    # Subcommand: send
    send_parser = subparsers.add_parser("send", help="Send daily digest email to user")
    add_user_selector_args(send_parser)
    send_parser.set_defaults(func=handle_send)

    # Subcommand: llm-check
    llm_check_parser = subparsers.add_parser(
        "llm-check",
        help="Run health check for user's configured LLM provider and model",
    )
    add_user_selector_args(llm_check_parser)
    llm_check_parser.add_argument(
        "--fallback",
        action="store_true",
        default=False,
        help="Check the configured fallback provider instead of primary",
    )
    llm_check_parser.set_defaults(func=handle_llm_check)

    # Subcommand: set-llm-key
    set_key_parser = subparsers.add_parser(
        "set-llm-key",
        help="Securely store API key for an LLM provider via hidden prompt",
    )
    add_user_selector_args(set_key_parser)
    set_key_parser.add_argument(
        "--provider",
        default="gemini",
        help="Provider to store key for (default: gemini)",
    )
    set_key_parser.set_defaults(func=handle_set_llm_key)

    # Subcommand: set-llm-settings
    set_settings_parser = subparsers.add_parser(
        "set-llm-settings",
        help="Configure LLM provider, model, and optional fallback provider",
    )
    add_user_selector_args(set_settings_parser)
    set_settings_parser.add_argument(
        "--provider",
        choices=["ollama", "gemini"],
        help="Primary LLM provider ('ollama' or 'gemini')",
    )
    set_settings_parser.add_argument(
        "--model",
        help="Primary LLM model name (e.g., 'qwen2.5:7b' or 'gemini-2.0-flash')",
    )
    set_settings_parser.add_argument(
        "--fallback-provider",
        help="Optional fallback LLM provider ('ollama', 'gemini', or 'none')",
    )
    set_settings_parser.add_argument(
        "--fallback-model",
        help="Optional fallback LLM model name",
    )
    set_settings_parser.set_defaults(func=handle_set_llm_settings)

    # Subcommand: confirm-profile
    confirm_parser = subparsers.add_parser(
        "confirm-profile",
        help="Validate and confirm profile_draft.json as a new active profile version",
    )
    add_user_selector_args(confirm_parser)
    confirm_parser.add_argument(
        "--file",
        default="profile_draft.json",
        help="Path to draft profile JSON file (default: profile_draft.json)",
    )
    confirm_parser.set_defaults(func=handle_confirm_profile)

    # Subcommand: onboard
    onboard_parser = subparsers.add_parser(
        "onboard",
        help="Run onboarding workflow (configure LLM, health check, upload and parse resume)",
    )
    add_user_selector_args(onboard_parser)
    onboard_parser.add_argument(
        "--resume-file",
        help="Path to text-based resume PDF",
    )
    onboard_parser.add_argument(
        "--confirm-hosted",
        action="store_true",
        default=False,
        help="Confirm transmission of resume text to hosted provider (e.g. Gemini)",
    )
    onboard_parser.add_argument(
        "--draft-file",
        default="profile_draft.json",
        help="Path to output draft file (default: profile_draft.json)",
    )
    onboard_parser.add_argument(
        "--readiness-only",
        action="store_true",
        default=False,
        help="Only run and print the readiness check report",
    )
    onboard_parser.set_defaults(func=handle_onboard)

    # Subcommand: dispatch
    dispatch_parser = subparsers.add_parser(
        "dispatch",
        help="Run daily pipeline dispatcher for active due users",
    )
    add_user_selector_args(dispatch_parser, required=False)
    dispatch_parser.set_defaults(func=handle_dispatch)

    # Subcommand: set-run-time
    set_run_time_parser = subparsers.add_parser(
        "set-run-time",
        help="Set or clear daily run time for a user (HH:MM 24-hr format)",
    )
    add_user_selector_args(set_run_time_parser, allow_email_alias=True)
    set_run_time_parser.add_argument(
        "--time",
        help="Daily run time in HH:MM format (24-hour machine local time)",
    )
    set_run_time_parser.add_argument(
        "--clear",
        action="store_true",
        default=False,
        help="Clear daily run time so user is due at any time",
    )
    set_run_time_parser.set_defaults(func=handle_set_run_time)

    # Subcommand: activate-user
    activate_parser = subparsers.add_parser(
        "activate-user",
        help="Activate an onboarded user after verifying all readiness checks",
    )
    add_user_selector_args(activate_parser, positional_email=True)
    activate_parser.set_defaults(func=handle_activate_user)

    # Subcommand: deactivate-user
    deactivate_parser = subparsers.add_parser(
        "deactivate-user",
        help="Deactivate a user to stop daily dispatch runs",
    )
    add_user_selector_args(deactivate_parser, positional_email=True)
    deactivate_parser.set_defaults(func=handle_deactivate_user)

    # Subcommand: history
    history_parser = subparsers.add_parser(
        "history",
        help="View recent daily run history and re-auth state for a user",
    )
    add_user_selector_args(history_parser, allow_email_alias=True)
    history_parser.add_argument(
        "--days",
        type=int,
        default=7,
        help="Number of recent runs to display (default: 7)",
    )
    history_parser.set_defaults(func=handle_history)

    # Subcommand: answers-init (Phase 6A)
    answers_init_parser = subparsers.add_parser(
        "answers-init",
        help="Interactive walkthrough to populate starter answers bank",
    )
    add_user_selector_args(answers_init_parser)
    answers_init_parser.set_defaults(func=handle_answers_init)

    # Subcommand: answers-set (Phase 6A)
    answers_set_parser = subparsers.add_parser(
        "answers-set",
        help="Add or update an entry in the answers bank",
    )
    add_user_selector_args(answers_set_parser)
    answers_set_parser.add_argument("--key", required=True, help="Unique answer key")
    answers_set_parser.add_argument(
        "--patterns",
        required=True,
        help="Comma-separated question patterns (e.g. 'notice period,availability')",
    )
    answers_set_parser.add_argument("--answer", required=True, help="Answer text")
    answers_set_parser.add_argument(
        "--category",
        choices=["standard", "sensitive"],
        default="standard",
        help="Answer category (default: standard)",
    )
    answers_set_parser.add_argument(
        "--yes",
        action="store_true",
        default=False,
        help="Confirm country-dependent warning without interactive prompt",
    )
    answers_set_parser.set_defaults(func=handle_answers_set)

    # Subcommand: answers-list (Phase 6A)
    answers_list_parser = subparsers.add_parser(
        "answers-list",
        help="List all stored answers grouped by category",
    )
    add_user_selector_args(answers_list_parser)
    answers_list_parser.set_defaults(func=handle_answers_list)

    # Subcommand: answers-delete (Phase 6A)
    answers_delete_parser = subparsers.add_parser(
        "answers-delete",
        help="Delete an entry from the answers bank by key",
    )
    add_user_selector_args(answers_delete_parser)
    answers_delete_parser.add_argument("--key", required=True, help="Key to delete")
    answers_delete_parser.set_defaults(func=handle_answers_delete)

    # Subcommand: list-jobs (Phase 6A)
    list_jobs_parser = subparsers.add_parser(
        "list-jobs",
        help="List recent scored jobs with id, score, platform, and application status",
    )
    add_user_selector_args(list_jobs_parser)
    list_jobs_parser.add_argument(
        "--limit", type=int, default=20, help="Max jobs to show (default: 20)"
    )
    list_jobs_parser.add_argument(
        "--platform", help="Optional platform filter (e.g. greenhouse, lever)"
    )
    list_jobs_parser.set_defaults(func=handle_list_jobs)

    # Subcommand: mark (Phase 6A)
    mark_parser = subparsers.add_parser(
        "mark",
        help="Mark an application status (applied, interview, rejected)",
    )
    add_user_selector_args(mark_parser)
    mark_parser.add_argument("--job-id", required=True, help="Job UUID")
    mark_parser.add_argument(
        "--status",
        required=True,
        help="Application status (applied, interview, rejected)",
    )
    mark_parser.add_argument("--note", help="Optional note")
    mark_parser.set_defaults(func=handle_mark)

    # Subcommand: cheat-sheet (Phase 6A)
    cheat_sheet_parser = subparsers.add_parser(
        "cheat-sheet",
        help="Generate self-contained HTML cheat sheet for a job and open in browser",
    )
    add_user_selector_args(cheat_sheet_parser)
    cheat_sheet_parser.add_argument("--job-id", help="Job UUID")
    cheat_sheet_parser.add_argument("--link", help="Job apply link")
    cheat_sheet_parser.add_argument(
        "--no-open",
        action="store_true",
        default=False,
        help="Do not open browser automatically",
    )
    cheat_sheet_parser.add_argument(
        "--no-track",
        action="store_true",
        default=False,
        help="Continue without prompting if link is not in database",
    )
    cheat_sheet_parser.set_defaults(func=handle_cheat_sheet)

    # Subcommand: prefill-llm-demo (Phase 6B developer command)
    prefill_demo_parser = subparsers.add_parser(
        "prefill-llm-demo",
        help="Developer demo: run map_fields and draft_answer on made-up sample data",
    )
    add_user_selector_args(prefill_demo_parser)
    prefill_demo_parser.set_defaults(func=handle_prefill_llm_demo)

    # Subcommand: snapshot-form (Phase 6C/6D developer command)
    snap_parser = subparsers.add_parser(
        "snapshot-form",
        help="Developer command: save rendered HTML snapshot of a form",
    )
    snap_parser.add_argument("--url", required=True, help="Form URL")
    snap_parser.add_argument(
        "--platform", choices=["greenhouse", "lever"], default="greenhouse"
    )
    snap_parser.set_defaults(func=handle_snapshot_form)

    # Subcommand: read-form (Phase 6C/6D developer command)
    read_form_parser = subparsers.add_parser(
        "read-form",
        help="Developer command: open form and print parsed fields",
    )
    read_form_parser.add_argument("--url", required=True, help="Form URL")
    read_form_parser.add_argument(
        "--platform", choices=["greenhouse", "lever"], default="greenhouse"
    )
    read_form_parser.set_defaults(func=handle_read_form)

    # Subcommand: fill-demo (Phase 6C/6D developer command)
    fill_demo_parser = subparsers.add_parser(
        "fill-demo",
        help="Developer command: deterministically fill bank-matched fields (no LLM, never submits)",
    )
    add_user_selector_args(fill_demo_parser)
    fill_demo_parser.add_argument("--url", required=True, help="Form URL")
    fill_demo_parser.add_argument(
        "--platform", choices=["greenhouse", "lever"], default="greenhouse"
    )
    fill_demo_parser.set_defaults(func=handle_fill_demo)

    # Subcommand: prefill (Phase 6E)
    prefill_parser = subparsers.add_parser(
        "prefill",
        help="Open a Greenhouse or Lever form in a visible browser and prefill it (never submits)",
    )
    add_user_selector_args(prefill_parser)
    prefill_parser.add_argument("--job-id", help="Job UUID (from list-jobs)")
    prefill_parser.add_argument("--link", help="Job apply link")
    prefill_parser.add_argument(
        "--no-track",
        action="store_true",
        default=False,
        help="Allow prefilling a link that is not in the database without tracking",
    )
    prefill_parser.set_defaults(func=handle_prefill)

    return parser


def main() -> None:
    """Main CLI entry point using argparse."""
    parser = build_parser()
    args = parser.parse_args()

    # Resolve user centrally for all user-scoped commands so every command works with --user-id or --user-email
    if args.command == "dispatch":
        if getattr(args, "user_id", None) or getattr(args, "user_email", None):
            with get_db_session() as session:
                user = resolve_user_from_args(session, args)
                args.user_id = str(user.id)
                args.user_email = user.email
    elif args.command not in _NON_USER_COMMANDS:
        with get_db_session() as session:
            user = resolve_user_from_args(session, args)
            args.user_id = str(user.id)
            args.user_email = user.email
            args.email = user.email

    args.func(args)


if __name__ == "__main__":
    main()
