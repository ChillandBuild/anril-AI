"""Random tokens for one-time links, and values only this server can read or make (a staff member's dashboard session, a
client's Google Drive key at rest)."""
import base64
import hashlib
import json
import os
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.config import settings
from app.staff_attendance import clock


def new_bytes(n: int) -> bytes:
    return secrets.token_bytes(n)  # tests replace this


def new() -> str:
    """The secret part of a link we send: 32 letters, digits, - and _."""
    return base64.urlsafe_b64encode(new_bytes(24)).decode()


def _key() -> bytes:
    base = settings.supabase_service_key
    if not base:
        raise RuntimeError("no server secret to seal with")
    return hashlib.sha256(f"{base}|anril-attendance-v1".encode()).digest()


def seal(value: dict, purpose: str, seconds: int | None = None) -> str:
    """Encrypted text only unseal() with the same purpose can read. seconds: after that it is worth nothing."""
    until = clock.now() + seconds if seconds else None
    nonce = os.urandom(12)
    data = AESGCM(_key()).encrypt(nonce, json.dumps([until, value]).encode(), purpose.encode())
    return base64.urlsafe_b64encode(nonce + data).decode().rstrip("=")


def unseal(text: str | None, purpose: str) -> dict | None:
    """None: changed, made for something else, or too old."""
    try:
        raw = base64.urlsafe_b64decode((text or "") + "=" * (-len(text or "") % 4))
        until, value = json.loads(AESGCM(_key()).decrypt(raw[:12], raw[12:], purpose.encode()))
    except (InvalidTag, ValueError):
        return None
    return None if until and until < clock.now() else value
