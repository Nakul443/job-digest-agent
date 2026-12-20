"""Secure storage and retrieval of LLM API keys in connections table."""

import json
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from jobagent.db.models import Connection, User
from jobagent.security import decrypt_payload, encrypt_payload

GEMINI_CONNECTION_KIND = "llm_gemini"


def save_gemini_api_key(
    session: Session, user_id: uuid.UUID, api_key: str
) -> Connection:
    """Encrypt and save or update Gemini API key in connections table."""
    user = session.get(User, user_id)
    if not user:
        raise ValueError(f"User {user_id} does not exist")

    clean_key = api_key.strip()
    if not clean_key:
        raise ValueError("API key cannot be empty")

    payload = json.dumps({"api_key": clean_key})
    encrypted_data = encrypt_payload(payload)

    conn = session.scalar(
        select(Connection).where(
            Connection.user_id == user_id,
            Connection.kind == GEMINI_CONNECTION_KIND,
        )
    )
    if conn:
        conn.encrypted_payload = encrypted_data
    else:
        conn = Connection(
            id=uuid.uuid4(),
            user_id=user_id,
            kind=GEMINI_CONNECTION_KIND,
            encrypted_payload=encrypted_data,
        )
        session.add(conn)

    session.commit()
    return conn


def load_gemini_api_key(session: Session, user_id: uuid.UUID) -> str | None:
    """Load and decrypt user's Gemini API key from connections table."""
    conn = session.scalar(
        select(Connection).where(
            Connection.user_id == user_id,
            Connection.kind == GEMINI_CONNECTION_KIND,
        )
    )
    if not conn:
        return None

    decrypted = decrypt_payload(conn.encrypted_payload)
    data = json.loads(decrypted)
    return data.get("api_key")
