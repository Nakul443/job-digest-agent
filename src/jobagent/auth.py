"""OAuth connection flow and token management."""

"""
1. run_oauth_flow() validates GOOGLE_CLIENT_SECRETS_FILE
    and runs a local read-only Gmail OAuth flow (gmail.readonly).
2. save_user_gmail_credentials() JSON-serializes tokens,
    Fernet-encrypts them, upserts the user's gmail Connection, and clears needs_reauth.
3. load_user_gmail_credentials() queries the Connection,
    decrypts the payload, and rebuilds Google Credentials.
4. If expired or invalid, it attempts a token refresh,
    re-encrypts the refreshed payload, and commits to Postgres.
5. On unrefreshable/revoked tokens,
    it sets needs_reauth and returns None.
"""


import json
import os
import uuid

from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from sqlalchemy import select
from sqlalchemy.orm import Session

from jobagent.config import get_settings
from jobagent.db.models import Connection, User
from jobagent.security import decrypt_payload, encrypt_payload

# ONLY read-only scope per instructions
GMAIL_READONLY_SCOPE = ["https://www.googleapis.com/auth/gmail.readonly"]


def run_oauth_flow(secrets_file: str | None = None) -> Credentials:
    """Run local browser OAuth consent flow requesting read-only Gmail access."""
    settings = get_settings()
    client_secrets = secrets_file or settings.GOOGLE_CLIENT_SECRETS_FILE
    if not client_secrets or not os.path.exists(client_secrets):
        raise FileNotFoundError(
            f"Google client secrets file not found: {client_secrets}. "
            "Please check GOOGLE_CLIENT_SECRETS_FILE in .env."
        )

    flow = InstalledAppFlow.from_client_secrets_file(
        client_secrets, scopes=GMAIL_READONLY_SCOPE
    )
    # Desktop installed app flow
    creds = flow.run_local_server(port=0)
    if not isinstance(creds, Credentials):
        raise TypeError(f"Unexpected credentials type: {type(creds)}")
    return creds


def save_user_gmail_credentials(
    session: Session, user_id: uuid.UUID, creds: Credentials
) -> Connection:
    """Encrypt and save or update user Gmail credentials in connections table."""
    user = session.get(User, user_id)
    if not user:
        raise ValueError(f"User {user_id} does not exist")

    token_dict = {
        "token": creds.token,
        "refresh_token": creds.refresh_token,
        "token_uri": creds.token_uri,
        "client_id": creds.client_id,
        "client_secret": creds.client_secret,
        "scopes": list(creds.scopes) if creds.scopes else GMAIL_READONLY_SCOPE,
    }
    encrypted_data = encrypt_payload(json.dumps(token_dict))

    conn = session.scalar(
        select(Connection).where(
            Connection.user_id == user_id, Connection.kind == "gmail"
        )
    )
    if conn:
        conn.encrypted_payload = encrypted_data
    else:
        conn = Connection(
            id=uuid.uuid4(),
            user_id=user_id,
            kind="gmail",
            encrypted_payload=encrypted_data,
        )
        session.add(conn)

    # Clear needs_reauth flag if it was set
    user.needs_reauth = False
    session.commit()
    return conn


def load_user_gmail_credentials(
    session: Session, user_id: uuid.UUID
) -> Credentials | None:
    """Load and decrypt user Gmail credentials, refreshing if expired."""
    conn = session.scalar(
        select(Connection).where(
            Connection.user_id == user_id, Connection.kind == "gmail"
        )
    )
    if not conn:
        return None

    decrypted = decrypt_payload(conn.encrypted_payload)
    token_dict = json.loads(decrypted)

    # A stored payload without a refresh token can never be renewed -> needs re-auth
    if not token_dict.get("refresh_token"):
        user = session.get(User, user_id)
        if user:
            user.needs_reauth = True
            session.commit()
        return None

    expiry_val = None
    if token_dict.get("expiry"):
        import datetime

        expiry_val = datetime.datetime.fromisoformat(token_dict["expiry"])

    creds = Credentials(
        token=token_dict.get("token"),
        refresh_token=token_dict.get("refresh_token"),
        token_uri=token_dict.get("token_uri"),
        client_id=token_dict.get("client_id"),
        client_secret=token_dict.get("client_secret"),
        scopes=token_dict.get("scopes", GMAIL_READONLY_SCOPE),
        expiry=expiry_val,
    )

    try:
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            # Save refreshed token
            token_dict["token"] = creds.token
            conn.encrypted_payload = encrypt_payload(json.dumps(token_dict))
            session.commit()
    except (GoogleAuthError, OSError):
        # Token cannot be refreshed (revoked or expired)
        user = session.get(User, user_id)
        if user:
            user.needs_reauth = True
            session.commit()
        return None

    if not creds.valid:
        # Try refreshing if possible, or return None
        try:
            creds.refresh(Request())
            token_dict["token"] = creds.token
            conn.encrypted_payload = encrypt_payload(json.dumps(token_dict))
            session.commit()
        except (GoogleAuthError, OSError):
            user = session.get(User, user_id)
            if user:
                user.needs_reauth = True
                session.commit()
            return None

    if not creds.valid:
        user = session.get(User, user_id)
        if user:
            user.needs_reauth = True
            session.commit()
        return None

    return creds
