"""Encryption utilities using Fernet."""

from cryptography.fernet import Fernet

from jobagent.config import get_settings


def get_fernet(key: str | None = None) -> Fernet:
    """Return a Fernet cipher instance using key or setting."""
    encryption_key = key or get_settings().TOKEN_ENCRYPTION_KEY
    if not encryption_key or not encryption_key.strip():
        raise ValueError("Missing TOKEN_ENCRYPTION_KEY in configuration")
    return Fernet(encryption_key.encode("utf-8"))


def encrypt_payload(payload: str, key: str | None = None) -> str:
    """Encrypt a plaintext string payload into ciphertext string."""
    fernet = get_fernet(key)
    return fernet.encrypt(payload.encode("utf-8")).decode("utf-8")


def decrypt_payload(ciphertext: str, key: str | None = None) -> str:
    """Decrypt a ciphertext string back into plaintext payload."""
    fernet = get_fernet(key)
    return fernet.decrypt(ciphertext.encode("utf-8")).decode("utf-8")
