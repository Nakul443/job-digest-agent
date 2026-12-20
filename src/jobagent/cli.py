"""Command-line interface for job-digest-agent operations."""

"""
1. `main()` parses CLI subcommands (`auth`, `ingest`, `parse`) with `--user-id`
    and dispatches to their handler functions (note: `ingest` is registered twice).
2. `handle_auth()` verifies the `User` UUID in Postgres, runs `run_oauth_flow()`,
    and saves the encrypted Gmail token via `save_user_gmail_credentials()`.
3. `handle_ingest()` verifies the user, calls `ingest_user_emails()`,
    prints the saved count, or exits 1 on error.
4. `handle_parse()` lazily imports `process_unparsed_emails()`,
    runs it for the user, and prints the parsed/partial/failed/skipped/job counts.
5. Each handler wraps its work in `get_db_session()`
    so the DB session closes automatically after execution.
"""

import argparse
import getpass
import sys
import uuid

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
        print(f"Step 5: Profile draft written successfully to {draft_file}")
        dropped = draft.get("dropped_by_verification", [])
        if dropped:
            print(
                f"  - Verification audit: {len(dropped)} items dropped (unverified against resume text):"
            )
            for item in dropped:
                print(f"    * [{item.get('type')}]: {item.get('value')}")
            print("    (You can re-add these by editing the draft file if needed.)")

        print(
            "\nNext step: Open and review 'profile_draft.json', make any corrections, and confirm:"
        )
        print(
            f"  python -m jobagent.cli confirm-profile --user-id {user.id} --file {draft_file}"
        )


def main() -> None:
    """Main CLI entry point using argparse."""
    parser = argparse.ArgumentParser(description="Job Digest Agent CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # Subcommand: auth
    auth_parser = subparsers.add_parser(
        "auth", help="Connect user Gmail account via OAuth"
    )
    auth_parser.add_argument("--user-id", required=True, help="User UUID to connect")
    auth_parser.set_defaults(func=handle_auth)

    # Subcommand: ingest
    ingest_parser = subparsers.add_parser(
        "ingest", help="Ingest job alert emails from Gmail"
    )
    ingest_parser.add_argument(
        "--user-id", required=True, help="User UUID to ingest emails for"
    )
    ingest_parser.set_defaults(func=handle_ingest)

    # Subcommand: parse
    parse_parser = subparsers.add_parser(
        "parse", help="Parse unparsed emails into job records"
    )
    parse_parser.add_argument(
        "--user-id", required=True, help="User UUID to parse emails for"
    )
    parse_parser.set_defaults(func=handle_parse)

    # Subcommand: normalize
    normalize_parser = subparsers.add_parser(
        "normalize", help="Normalize and deduplicate parsed jobs"
    )
    normalize_parser.add_argument(
        "--user-id", required=True, help="User UUID to normalize jobs for"
    )
    normalize_parser.set_defaults(func=handle_normalize)

    # Subcommand: profile
    profile_parser = subparsers.add_parser(
        "profile", help="Load or update user profile from a JSON file"
    )
    profile_parser.add_argument(
        "--user-id", required=True, help="User UUID to associate profile with"
    )
    profile_parser.add_argument(
        "--file", required=True, help="Path to profile JSON file"
    )
    profile_parser.set_defaults(func=handle_profile)

    # Subcommand: score
    score_parser = subparsers.add_parser(
        "score", help="Score normalized jobs against current profile"
    )
    score_parser.add_argument(
        "--user-id", required=True, help="User UUID to score jobs for"
    )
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
    digest_parser.add_argument(
        "--user-id", required=True, help="User UUID to build digest for"
    )
    digest_parser.set_defaults(func=handle_digest)

    # Subcommand: send
    send_parser = subparsers.add_parser("send", help="Send daily digest email to user")
    send_parser.add_argument(
        "--user-id", required=True, help="User UUID to send digest for"
    )
    send_parser.set_defaults(func=handle_send)

    # Subcommand: llm-check
    llm_check_parser = subparsers.add_parser(
        "llm-check",
        help="Run health check for user's configured LLM provider and model",
    )
    llm_check_parser.add_argument(
        "--user-id", required=True, help="User UUID to check LLM for"
    )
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
    set_key_parser.add_argument(
        "--user-id", required=True, help="User UUID to store key for"
    )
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
    set_settings_parser.add_argument(
        "--user-id", required=True, help="User UUID to update settings for"
    )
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
    confirm_parser.add_argument(
        "--user-id", required=True, help="User UUID to confirm profile for"
    )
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
    onboard_parser.add_argument("--user-id", required=True, help="User UUID to onboard")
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

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
