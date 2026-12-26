"""Where Release B keeps provider keys: AES-GCM ciphertext in Postgres (an encrypted SQLite file offline), never plaintext.

The vault (gateway/credentials.py) stores only an opaque reference; this backend holds the ciphertext.
AES-256-GCM, key from ANRIL_RELEASE_B_SECRET_KEY (32 bytes, base64). The reference is bound into the
authenticated data, so a ciphertext copied under another reference does not decrypt.
"""

from __future__ import annotations

import base64
import os
import sqlite3
import threading
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.companion.release_b_pg import PgTarget, open_db, require_local_allowed

KEY_ENV = "ANRIL_RELEASE_B_SECRET_KEY"


class SecretKeyMissing(RuntimeError):
    pass


def load_key(raw: str | None = None) -> bytes:
    raw = os.getenv(KEY_ENV, "") if raw is None else raw
    try:
        key = base64.b64decode(raw.strip(), validate=True)
    except Exception:
        key = b""
    if len(key) != 32:
        raise SecretKeyMissing(f"{KEY_ENV} must be 32 bytes, base64-encoded")
    return key


def _tenant_of(secret_ref: str) -> str | None:
    """The vault writes references as "vault://<tenant>/<provider>/<route>/<id>"; the tenant scopes the row."""
    if secret_ref.startswith("vault://"):
        tenant = secret_ref[len("vault://"):].split("/", 1)[0]
        return tenant or None
    return None


class EncryptedSecretBackend:
    def __init__(self, path: "str | Path | PgTarget", key: bytes) -> None:
        self._aead = AESGCM(key)
        self._lock = threading.RLock()
        self._pg = isinstance(path, PgTarget)
        if self._pg:
            self._db = open_db(path)   # table release_b.rb_secrets (ciphertext only) comes from the SQL part
            self._conn = self._db
            return
        require_local_allowed("EncryptedSecretBackend")
        if str(path) == ":memory:":
            raise ValueError("Provider keys must survive a restart")
        p = Path(path)
        p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not p.exists():
            p.touch(mode=0o600)
        os.chmod(p, 0o600)
        self._conn = sqlite3.connect(str(p), check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA secure_delete=ON")
        self._conn.execute("CREATE TABLE IF NOT EXISTS rb_secrets (ref TEXT PRIMARY KEY, nonce BLOB, ct BLOB)")

    def put(self, secret_ref: str, plaintext: str) -> None:
        nonce = os.urandom(12)
        ct = self._aead.encrypt(nonce, plaintext.encode("utf-8"), secret_ref.encode("utf-8"))
        if self._pg:
            tenant = _tenant_of(secret_ref)
            with self._db.tx(tenant=tenant) as tx:
                tx.execute("INSERT INTO rb_secrets (ref, tenant_id, nonce, ct) VALUES (?,?,?,?) "
                           "ON CONFLICT (ref) DO UPDATE SET tenant_id = excluded.tenant_id, nonce = excluded.nonce, "
                           "ct = excluded.ct", (secret_ref, tenant, nonce, ct))
            return
        with self._lock:
            self._conn.execute("INSERT OR REPLACE INTO rb_secrets VALUES (?,?,?)", (secret_ref, nonce, ct))

    def get(self, secret_ref: str) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT nonce, ct FROM rb_secrets WHERE ref=?", (secret_ref,)).fetchone()
        if row is not None:
            row = (bytes(row[0]), bytes(row[1]))
        if row is None:
            return None
        try:
            return self._aead.decrypt(row[0], row[1], secret_ref.encode("utf-8")).decode("utf-8")
        except Exception:
            return None   # wrong key or tampered row: treated as no key, so the call is refused

    def delete(self, secret_ref: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM rb_secrets WHERE ref=?", (secret_ref,))

    def close(self) -> None:
        if self._pg:
            return      # the pool is shared by every Release B store; the server closes it once
        with self._lock:
            self._conn.close()

    def __repr__(self) -> str:
        return "EncryptedSecretBackend(<redacted>)"
