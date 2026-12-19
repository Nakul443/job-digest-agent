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

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
