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

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
