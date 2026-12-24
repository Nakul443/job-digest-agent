"""User management helpers: create-user, list-users, and unified user lookup."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from jobagent.db.models import User, UserSettings


def create_user_with_settings(session: Session, email: str) -> tuple[User, bool]:
    """Create a user (status='incomplete') and default UserSettings in one transaction.

    Safe to rerun: if the user already exists, creates UserSettings only if missing.
    Returns (user, created_new_user).
    """
    email_clean = (email or "").strip()
    if not email_clean or "@" not in email_clean:
        raise ValueError(f"Invalid email address: '{email}'")

    existing = session.scalar(select(User).where(User.email == email_clean))
    if existing:
        settings = session.get(UserSettings, existing.id)
        if not settings:
            session.add(UserSettings(user_id=existing.id))
            session.commit()
        return existing, False

    user = User(
        id=uuid.uuid4(),
        email=email_clean,
        status="incomplete",
    )
    settings = UserSettings(user_id=user.id)
    session.add_all([user, settings])
    session.commit()
    return user, True


def list_all_users(session: Session) -> list[User]:
    """Return all users ordered by creation date."""
    return list(session.scalars(select(User).order_by(User.created_at.asc())).all())


def resolve_user(
    session: Session,
    user_id: str | None = None,
    user_email: str | None = None,
) -> User:
    """Resolve a User by either UUID string or email address, raising ValueError with a clear message."""
    if user_id and user_email:
        raise ValueError("Specify either --user-id or --user-email, not both.")
    if not user_id and not user_email:
        raise ValueError("Provide either --user-id or --user-email.")

    if user_id:
        try:
            uid = uuid.UUID(user_id.strip())
        except ValueError as exc:
            raise ValueError(f"Invalid user UUID: '{user_id}'.") from exc
        user = session.get(User, uid)
        if not user:
            raise ValueError(f"User not found for id '{uid}'.")
        return user

    email_clean = (user_email or "").strip()
    user = session.scalar(select(User).where(User.email == email_clean))
    if not user:
        raise ValueError(f"User not found for email '{email_clean}'.")
    return user
