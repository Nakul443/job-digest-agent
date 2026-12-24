"""Unit and integration tests for Sub-phase 2A: Gmail Ingestor."""

import base64
import datetime
import json
import os
import uuid
from collections.abc import Generator
from unittest.mock import MagicMock

import pytest
from cryptography.fernet import Fernet
from dotenv import dotenv_values
from googleapiclient.errors import HttpError
from httplib2 import Response
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from jobagent.auth import load_user_gmail_credentials, save_user_gmail_credentials
from jobagent.db.models import Connection, RawEmail, Run, User, UserSettings
from jobagent.ingestor import ingest_user_emails
from jobagent.security import decrypt_payload, encrypt_payload

_env_vars = dotenv_values(".env")
TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL") or _env_vars.get("TEST_DATABASE_URL")


@pytest.fixture(scope="module")
def sample_encryption_key() -> str:
    """Generate a test Fernet key."""
    return Fernet.generate_key().decode()


@pytest.fixture
def db_session_2a(
    monkeypatch: pytest.MonkeyPatch, sample_encryption_key: str, test_engine: Engine
) -> Generator[Session, None, None]:
    """Provide a database session rolled back after each test."""
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", sample_encryption_key)

    connection = test_engine.connect()
    transaction = connection.begin()
    session_factory = sessionmaker(bind=connection, autoflush=False, autocommit=False)
    session = session_factory()

    try:
        yield session
    finally:
        session.close()
        if transaction.is_active:
            transaction.rollback()
        connection.close()


@pytest.fixture
def test_user(db_session_2a: Session) -> User:
    """Create a sample user and settings in the test DB."""
    user = User(id=uuid.uuid4(), email=f"user_{uuid.uuid4().hex[:6]}@example.com")
    settings = UserSettings(user_id=user.id, first_run_lookback_days=7)
    db_session_2a.add_all([user, settings])
    db_session_2a.flush()
    return user


def _build_mock_message(
    msg_id: str,
    sender: str,
    subject: str,
    html: str | None = None,
    text: str | None = None,
    date_str: str = "Fri, 18 Dec 2026 10:00:00 +0000",
) -> dict:
    """Helper to build a Gmail message structure."""
    headers = [
        {"name": "From", "value": sender},
        {"name": "Subject", "value": subject},
        {"name": "Date", "value": date_str},
    ]

    parts = []
    if html:
        parts.append(
            {
                "mimeType": "text/html",
                "body": {
                    "data": base64.urlsafe_b64encode(html.encode("utf-8")).decode(
                        "ASCII"
                    )
                },
            }
        )
    if text:
        parts.append(
            {
                "mimeType": "text/plain",
                "body": {
                    "data": base64.urlsafe_b64encode(text.encode("utf-8")).decode(
                        "ASCII"
                    )
                },
            }
        )

    payload = {"headers": headers, "parts": parts}
    if not parts and text:
        payload["mimeType"] = "text/plain"
        payload["body"] = {
            "data": base64.urlsafe_b64encode(text.encode("utf-8")).decode("ASCII")
        }
    elif not parts and html:
        payload["mimeType"] = "text/html"
        payload["body"] = {
            "data": base64.urlsafe_b64encode(html.encode("utf-8")).decode("ASCII")
        }

    return {
        "id": msg_id,
        "internalDate": "1797583913000",
        "payload": payload,
    }


def _create_mock_gmail_service(
    messages_list: list[dict], message_details: dict[str, dict]
) -> MagicMock:
    """Create a mock Gmail API resource."""
    service = MagicMock()
    users_mock = MagicMock()
    messages_mock = MagicMock()

    service.users.return_value = users_mock
    users_mock.messages.return_value = messages_mock

    # Mock list
    list_req = MagicMock()
    list_req.execute.return_value = {"messages": messages_list, "nextPageToken": None}
    messages_mock.list.return_value = list_req

    # Mock get
    def mock_get(userId: str, id: str, format: str = "full"):
        get_req = MagicMock()
        if id in message_details:
            get_req.execute.return_value = message_details[id]
        else:
            resp = Response({"status": 404})
            raise HttpError(resp, b"Message not found")
        return get_req

    messages_mock.get.side_effect = mock_get
    return service


# --- TEST CASES REQUIRED BY SECTION 8 ---


def test_1_new_emails_saved_with_unparsed_status(
    db_session_2a: Session, test_user: User
) -> None:
    """1. New emails are saved with status unparsed and the correct run."""
    mock_msg = _build_mock_message(
        "msg_1", "alerts@linkedin.com", "Job Alert", html="<p>Job 1</p>"
    )
    service = _create_mock_gmail_service([{"id": "msg_1"}], {"msg_1": mock_msg})
    mapping = {"alerts@linkedin.com": "linkedin"}

    count = ingest_user_emails(
        db_session_2a, test_user.id, service=service, sender_mapping=mapping
    )
    assert count == 1

    email_row = db_session_2a.scalar(
        select(RawEmail).where(
            RawEmail.user_id == test_user.id, RawEmail.gmail_message_id == "msg_1"
        )
    )
    assert email_row is not None
    assert email_row.status == "unparsed"
    assert email_row.source == "linkedin"
    assert email_row.html_body == "<p>Job 1</p>"
    assert email_row.run_id is not None


def test_2_rerunning_saves_nothing_new(db_session_2a: Session, test_user: User) -> None:
    """2. Re-running saves nothing new (message ID uniqueness)."""
    mock_msg = _build_mock_message(
        "msg_2", "alerts@linkedin.com", "Job Alert", html="<p>Job 2</p>"
    )
    service = _create_mock_gmail_service([{"id": "msg_2"}], {"msg_2": mock_msg})
    mapping = {"alerts@linkedin.com": "linkedin"}

    count1 = ingest_user_emails(
        db_session_2a, test_user.id, service=service, sender_mapping=mapping
    )
    assert count1 == 1

    # Second run with same service / messages
    count2 = ingest_user_emails(
        db_session_2a, test_user.id, service=service, sender_mapping=mapping
    )
    assert count2 == 0

    all_emails = db_session_2a.scalars(
        select(RawEmail).where(
            RawEmail.user_id == test_user.id, RawEmail.gmail_message_id == "msg_2"
        )
    ).all()
    assert len(all_emails) == 1


def test_3_emails_with_only_plain_text_still_stored(
    db_session_2a: Session, test_user: User
) -> None:
    """3. Emails with only a plain-text body are still stored."""
    mock_msg = _build_mock_message(
        "msg_txt",
        "alerts@linkedin.com",
        "Job Alert",
        html=None,
        text="Plain text job body",
    )
    service = _create_mock_gmail_service([{"id": "msg_txt"}], {"msg_txt": mock_msg})
    mapping = {"alerts@linkedin.com": "linkedin"}

    count = ingest_user_emails(
        db_session_2a, test_user.id, service=service, sender_mapping=mapping
    )
    assert count == 1

    email_row = db_session_2a.scalar(
        select(RawEmail).where(
            RawEmail.user_id == test_user.id, RawEmail.gmail_message_id == "msg_txt"
        )
    )
    assert email_row is not None
    assert email_row.html_body == "Plain text job body"


def test_4_expired_or_invalid_token_sets_needs_reauth(
    db_session_2a: Session, test_user: User
) -> None:
    """4. Expired or invalid token sets needs_reauth and fails the run cleanly."""
    # Store dummy invalid token connection
    token_dict = {"token": "expired_token", "refresh_token": None}
    conn = Connection(
        id=uuid.uuid4(),
        user_id=test_user.id,
        kind="gmail",
        encrypted_payload=encrypt_payload(json.dumps(token_dict)),
    )
    db_session_2a.add(conn)
    db_session_2a.flush()

    mapping = {"alerts@linkedin.com": "linkedin"}
    # Call without service to trigger token loading
    count = ingest_user_emails(
        db_session_2a, test_user.id, service=None, sender_mapping=mapping
    )
    assert count == 0

    db_session_2a.refresh(test_user)
    assert test_user.needs_reauth is True

    run = db_session_2a.scalar(select(Run).where(Run.user_id == test_user.id))
    assert run is not None
    assert run.status == "running"
    assert run.current_step == "auth_failed"
    assert "token expired or revoked" in (run.error_note or "")


def test_5_zero_new_emails_ends_normally(
    db_session_2a: Session, test_user: User
) -> None:
    """5. Zero new emails ends normally with emails_read = 0."""
    service = _create_mock_gmail_service([], {})
    mapping = {"alerts@linkedin.com": "linkedin"}

    count = ingest_user_emails(
        db_session_2a, test_user.id, service=service, sender_mapping=mapping
    )
    assert count == 0

    run = db_session_2a.scalar(select(Run).where(Run.user_id == test_user.id))
    assert run is not None
    assert run.status == "running"
    assert run.current_step == "ingest_finished"
    assert run.emails_read == 0


def test_6_network_error_retries_and_fails_run(
    db_session_2a: Session, test_user: User
) -> None:
    """6. Network error retries, then fails the run without losing saved rows."""
    service = MagicMock()
    users_mock = MagicMock()
    service.users.return_value = users_mock
    messages_mock = MagicMock()
    users_mock.messages.return_value = messages_mock

    # List raises network error on all retries
    list_req = MagicMock()
    resp = Response({"status": 500})
    list_req.execute.side_effect = HttpError(resp, b"Backend error")
    messages_mock.list.return_value = list_req

    mapping = {"alerts@linkedin.com": "linkedin"}
    count = ingest_user_emails(
        db_session_2a,
        test_user.id,
        service=service,
        max_retries=2,
        sender_mapping=mapping,
    )
    assert count == 0

    run = db_session_2a.scalar(select(Run).where(Run.user_id == test_user.id))
    assert run is not None
    assert run.status == "running"
    assert run.current_step == "network_error"


def test_7_token_stored_encrypted_never_plain(
    db_session_2a: Session, test_user: User
) -> None:
    """7. Token payload is stored encrypted, never plain."""
    creds_mock = MagicMock()
    creds_mock.token = "super_secret_token_12345"
    creds_mock.refresh_token = "refresh_secret_67890"
    creds_mock.token_uri = "https://oauth2.googleapis.com/token"
    creds_mock.client_id = "test_client_id"
    creds_mock.client_secret = "test_client_secret"
    creds_mock.scopes = ["https://www.googleapis.com/auth/gmail.readonly"]

    conn = save_user_gmail_credentials(db_session_2a, test_user.id, creds_mock)

    # Check raw value in database
    raw_payload = conn.encrypted_payload
    assert "super_secret_token_12345" not in raw_payload
    assert "refresh_secret_67890" not in raw_payload

    # Check decrypting recovers the payload
    decrypted = decrypt_payload(raw_payload)
    assert "super_secret_token_12345" in decrypted


def test_8_ingestor_refuses_to_run_when_source_config_empty(
    db_session_2a: Session, test_user: User
) -> None:
    """8. The Ingestor refuses to run when the source config is empty."""
    service = _create_mock_gmail_service([], {})
    with pytest.raises(ValueError) as exc:
        ingest_user_emails(
            db_session_2a, test_user.id, service=service, sender_mapping={}
        )

    assert "Source config is empty" in str(exc.value)


def test_9_deleting_user_deletes_connection_and_raw_emails(
    db_session_2a: Session,
) -> None:
    """9. Deleting the user deletes their connection and raw emails."""
    user = User(id=uuid.uuid4(), email="cascade_user_2a@example.com")
    db_session_2a.add(user)
    db_session_2a.flush()

    conn = Connection(
        id=uuid.uuid4(),
        user_id=user.id,
        kind="gmail",
        encrypted_payload="encrypted_token_dummy",
    )
    email = RawEmail(
        id=uuid.uuid4(),
        user_id=user.id,
        gmail_message_id="msg_cascade_2a",
        status="unparsed",
    )
    db_session_2a.add_all([conn, email])
    db_session_2a.flush()

    # Delete user
    db_session_2a.delete(user)
    db_session_2a.flush()

    # Verify children cascade deleted
    assert (
        db_session_2a.scalar(select(Connection).where(Connection.user_id == user.id))
        is None
    )
    assert (
        db_session_2a.scalar(select(RawEmail).where(RawEmail.user_id == user.id))
        is None
    )


def test_10_expired_token_with_refresh_token_refreshes_and_saves_encrypted(
    db_session_2a: Session, test_user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """10. Expired token with refresh token refreshes via mocked Request and saves encrypted."""
    from google.oauth2.credentials import Credentials
    from jobagent.auth import load_user_gmail_credentials

    past_expiry = (datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=1)).replace(
        tzinfo=None
    )
    token_dict = {
        "token": "old_access_token",
        "refresh_token": "valid_refresh_token",
        "token_uri": "https://oauth2.googleapis.com/token",
        "client_id": "fake_client_id",
        "client_secret": "fake_client_secret",
        "expiry": past_expiry.isoformat(),
    }
    conn = Connection(
        id=uuid.uuid4(),
        user_id=test_user.id,
        kind="gmail",
        encrypted_payload=encrypt_payload(json.dumps(token_dict)),
    )
    db_session_2a.add(conn)
    db_session_2a.commit()

    refreshed_called = False

    def fake_refresh(self: Credentials, request: object) -> None:
        nonlocal refreshed_called
        refreshed_called = True
        self.token = "brand_new_access_token"
        self.expiry = (
            datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=1)
        ).replace(tzinfo=None)

    monkeypatch.setattr(Credentials, "refresh", fake_refresh)
    monkeypatch.setattr("jobagent.auth.Request", lambda: object())

    creds = load_user_gmail_credentials(db_session_2a, test_user.id)
    assert refreshed_called is True
    assert creds is not None
    assert creds.token == "brand_new_access_token"

    db_session_2a.refresh(conn)
    assert "brand_new_access_token" not in conn.encrypted_payload
    saved = json.loads(decrypt_payload(conn.encrypted_payload))
    assert saved["token"] == "brand_new_access_token"


def test_11_refresh_auth_error_sets_needs_reauth(
    db_session_2a: Session, test_user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """11. A refresh that raises GoogleAuthError sets needs_reauth and returns None."""
    from google.auth.exceptions import RefreshError
    from google.oauth2.credentials import Credentials
    from jobagent.auth import load_user_gmail_credentials

    past_expiry = (datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=1)).replace(
        tzinfo=None
    )
    token_dict = {
        "token": "old_access_token",
        "refresh_token": "revoked_refresh_token",
        "token_uri": "https://oauth2.googleapis.com/token",
        "client_id": "fake_client_id",
        "client_secret": "fake_client_secret",
        "expiry": past_expiry.isoformat(),
    }
    conn = Connection(
        id=uuid.uuid4(),
        user_id=test_user.id,
        kind="gmail",
        encrypted_payload=encrypt_payload(json.dumps(token_dict)),
    )
    db_session_2a.add(conn)
    db_session_2a.commit()

    def failing_refresh(self: Credentials, request: object) -> None:
        raise RefreshError("invalid_grant: Token has been expired or revoked.")

    monkeypatch.setattr(Credentials, "refresh", failing_refresh)
    monkeypatch.setattr("jobagent.auth.Request", lambda: object())

    creds = load_user_gmail_credentials(db_session_2a, test_user.id)
    assert creds is None
    db_session_2a.refresh(test_user)
    assert test_user.needs_reauth is True
