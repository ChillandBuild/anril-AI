"""Consent-gated intra-tenant memory sharing store (isolated/OFF by default).

Enforces Decision 10:
- Zero cross-client sharing — even when two different clients have identical `end_user_id`.
- Checks tenant, user, profile, source_agent, target_agent, data_category, purpose,
  consent scope, and revocation before every retrieval and prompt build.
- Grants are strictly directional (A -> B NEVER authorizes B -> A).
- Revocation immediately stops access.
- Uses references (`source_memory_id`) rather than copying memory plaintext.
"""

from __future__ import annotations

import secrets
import sqlite3
import threading
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from app.companion import release_b_pg
from app.companion.agent_config import EffectiveConfig, PermissionDeniedError


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_aware(dt: datetime) -> datetime:
    if dt.utcoffset() is None:
        raise ValueError("Timezone-aware datetime is required")
    return dt.astimezone(timezone.utc)


@dataclass(frozen=True)
class SharingGrant:
    grant_id: str
    tenant_id: str
    end_user_id: str
    profile_id: str
    source_agent_id: str
    target_agent_id: str
    data_category: str
    purpose: str
    consent_scope: str
    granted_by: str
    granted_at: str
    expires_at: str | None = None
    revoked_at: str | None = None
    revoked_by: str | None = None


@dataclass(frozen=True)
class MemoryReference:
    """Pointer to a source agent's memory record. Never duplicates plaintext."""

    ref_id: str
    tenant_id: str
    end_user_id: str
    profile_id: str
    source_agent_id: str
    source_memory_id: str
    data_category: str
    created_at: str


@dataclass(frozen=True)
class AccessDecision:
    allowed: bool
    reason: str
    grant_id: str | None = None


@dataclass(frozen=True)
class SharedItem:
    ref_id: str
    source_agent_id: str
    source_memory_id: str
    data_category: str
    content: str
    grant_id: str


class SharingStore:
    """SQLite-backed directional intra-tenant consent & reference store."""

    def __init__(self, path: "str | Path | release_b_pg.PgTarget" = ":memory:"):
        self._lock = threading.RLock()
        self._pg = isinstance(path, release_b_pg.PgTarget)
        if self._pg:
            # Postgres: the tables come from DRAFT_release_b_postgres_40_lifecycle.sql, nothing is created here.
            self._db = self._conn = release_b_pg.open_db(path)
            return
        release_b_pg.require_local_allowed("SharingStore")
        if str(path) == ":memory:":
            self._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        else:
            p = Path(path)
            p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(p), check_same_thread=False, isolation_level=None)
            try:
                p.chmod(0o600)
            except OSError:
                pass
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(
            """
            PRAGMA secure_delete = ON;
            CREATE TABLE IF NOT EXISTS sharing_grants (
                grant_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                end_user_id TEXT NOT NULL,
                profile_id TEXT NOT NULL,
                source_agent_id TEXT NOT NULL,
                target_agent_id TEXT NOT NULL,
                data_category TEXT NOT NULL,
                purpose TEXT NOT NULL,
                consent_scope TEXT NOT NULL,
                granted_by TEXT NOT NULL,
                granted_at TEXT NOT NULL,
                expires_at TEXT,
                revoked_at TEXT,
                revoked_by TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_grants_lookup
                ON sharing_grants (
                    tenant_id, end_user_id, profile_id,
                    source_agent_id, target_agent_id,
                    data_category, purpose, consent_scope
                );
            CREATE TABLE IF NOT EXISTS memory_references (
                ref_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                end_user_id TEXT NOT NULL,
                profile_id TEXT NOT NULL,
                source_agent_id TEXT NOT NULL,
                source_memory_id TEXT NOT NULL,
                data_category TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE (tenant_id, end_user_id, profile_id, source_agent_id, source_memory_id)
            );
            """
        )

    @contextmanager
    def _tx(self, tenant: str | None = None, lock: str | None = None):
        """One write transaction. SQLite: BEGIN IMMEDIATE. Postgres: a real transaction, tenant-scoped by RLS."""
        if self._pg:
            with self._db.tx(tenant=tenant, lock=lock) as tx:
                yield tx
            return
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def _read(self, sql: str, params: tuple, tenant: str | None = None):
        if self._pg:
            with self._db.tx(tenant=tenant) as tx:
                return tx.execute(sql, params).fetchall()
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def close(self) -> None:
        if self._pg:
            return   # the pool is shared by every Release B store; its owner closes it
        with self._lock:
            self._conn.close()

    def grant_consent(
        self,
        *,
        tenant_id: str,
        end_user_id: str,
        profile_id: str,
        source_agent_id: str,
        target_agent_id: str,
        data_category: str,
        purpose: str,
        consent_scope: str,
        granted_by: str,
        target_tenant_id: str | None = None,
        expires_at: datetime | None = None,
        now: datetime | None = None,
    ) -> SharingGrant:
        """Create a directional intra-tenant grant (source_agent -> target_agent only)."""
        if target_tenant_id is not None and target_tenant_id != tenant_id:
            raise PermissionDeniedError("Cross-tenant memory sharing is forbidden")
        if not all((tenant_id, end_user_id, profile_id, source_agent_id, target_agent_id, data_category, purpose, consent_scope, granted_by)):
            raise ValueError("All grant scope fields are required")
        if source_agent_id == target_agent_id:
            raise ValueError("source_agent_id and target_agent_id must differ")

        ts = _ensure_aware(now or _now_utc()).isoformat()
        exp = _ensure_aware(expires_at).isoformat() if expires_at is not None else None
        grant_id = f"sg_{secrets.token_urlsafe(12)}"
        grant = SharingGrant(
            grant_id=grant_id,
            tenant_id=tenant_id,
            end_user_id=end_user_id,
            profile_id=profile_id,
            source_agent_id=source_agent_id,
            target_agent_id=target_agent_id,
            data_category=data_category,
            purpose=purpose,
            consent_scope=consent_scope,
            granted_by=granted_by,
            granted_at=ts,
            expires_at=exp,
        )
        with self._tx(tenant_id) as conn:
            conn.execute(
                """INSERT INTO sharing_grants (
                    grant_id, tenant_id, end_user_id, profile_id,
                    source_agent_id, target_agent_id, data_category, purpose,
                    consent_scope, granted_by, granted_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    grant.grant_id, grant.tenant_id, grant.end_user_id, grant.profile_id,
                    grant.source_agent_id, grant.target_agent_id, grant.data_category, grant.purpose,
                    grant.consent_scope, grant.granted_by, grant.granted_at, grant.expires_at,
                ),
            )
        return grant

    def revoke_grant(
        self,
        *,
        tenant_id: str,
        grant_id: str,
        revoked_by: str,
        now: datetime | None = None,
    ) -> SharingGrant:
        """Immediately revoke a grant; access stops on the very next check."""
        ts = _ensure_aware(now or _now_utc()).isoformat()
        with self._tx(tenant_id) as conn:
            row = conn.execute(
                "SELECT * FROM sharing_grants WHERE tenant_id=? AND grant_id=?",
                (tenant_id, grant_id),
            ).fetchone()
            if row is None:
                raise PermissionDeniedError("Grant not found in tenant")
            conn.execute(
                "UPDATE sharing_grants SET revoked_at=?, revoked_by=? WHERE tenant_id=? AND grant_id=?",
                (ts, revoked_by, tenant_id, grant_id),
            )
            updated = conn.execute(
                "SELECT * FROM sharing_grants WHERE tenant_id=? AND grant_id=?",
                (tenant_id, grant_id),
            ).fetchone()
        return SharingGrant(**dict(updated))

    def register_reference(
        self,
        *,
        tenant_id: str,
        end_user_id: str,
        profile_id: str,
        source_agent_id: str,
        source_memory_id: str,
        data_category: str,
        now: datetime | None = None,
    ) -> MemoryReference:
        """Register a pointer to a source memory WITHOUT copying its plaintext."""
        ts = _ensure_aware(now or _now_utc()).isoformat()
        ref_id = f"mr_{secrets.token_urlsafe(12)}"
        with self._tx(tenant_id) as conn:
            if self._pg:
                # Two servers registering the same pointer at once: the unique key decides, not a read.
                conn.execute(
                    """INSERT INTO memory_references (
                        ref_id, tenant_id, end_user_id, profile_id,
                        source_agent_id, source_memory_id, data_category, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (tenant_id, end_user_id, profile_id, source_agent_id, source_memory_id) DO NOTHING""",
                    (ref_id, tenant_id, end_user_id, profile_id, source_agent_id, source_memory_id, data_category, ts),
                )
            existing = conn.execute(
                """SELECT * FROM memory_references
                   WHERE tenant_id=? AND end_user_id=? AND profile_id=?
                     AND source_agent_id=? AND source_memory_id=?""",
                (tenant_id, end_user_id, profile_id, source_agent_id, source_memory_id),
            ).fetchone()
            if existing is not None:
                return MemoryReference(**dict(existing))
            conn.execute(
                """INSERT INTO memory_references (
                    ref_id, tenant_id, end_user_id, profile_id,
                    source_agent_id, source_memory_id, data_category, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (ref_id, tenant_id, end_user_id, profile_id, source_agent_id, source_memory_id, data_category, ts),
            )
        return MemoryReference(
            ref_id=ref_id,
            tenant_id=tenant_id,
            end_user_id=end_user_id,
            profile_id=profile_id,
            source_agent_id=source_agent_id,
            source_memory_id=source_memory_id,
            data_category=data_category,
            created_at=ts,
        )

    def remove_references_for_memory(self, tenant_id: str, end_user_id: str, source_memory_id: str) -> int:
        with self._tx(tenant_id) as conn:
            cur = conn.execute(
                "DELETE FROM memory_references WHERE tenant_id=? AND end_user_id=? AND source_memory_id=?",
                (tenant_id, end_user_id, source_memory_id),
            )
            return cur.rowcount

    def check_access(
        self,
        *,
        tenant_id: str,
        end_user_id: str,
        profile_id: str,
        source_agent_id: str,
        target_agent_id: str,
        data_category: str,
        purpose: str,
        consent_scope: str,
        target_tenant_id: str | None = None,
        sharing_enabled: bool = False,
        target_config: EffectiveConfig | None = None,
        source_config: EffectiveConfig | None = None,
        now: datetime | None = None,
    ) -> AccessDecision:
        """Verify all consent and isolation boundaries before retrieval or prompt build.

        Directional sharing requires opt-in on BOTH source and target agents when configs
        are supplied. `source_config` is optional for backwards compatibility.
        """
        if target_tenant_id is not None and target_tenant_id != tenant_id:
            return AccessDecision(False, "cross_tenant_denied")

        # Require source agent opt-in whenever source_config is provided (Medium #12).
        if source_config is not None:
            if source_config.tenant_id != tenant_id or source_config.agent_id != source_agent_id:
                return AccessDecision(False, "source_config_mismatch")
            if not source_config.sharing_enabled:
                return AccessDecision(False, "source_sharing_disabled")

        # Isolated (OFF) by default: explicit opt-in required on target config or flag.
        if target_config is not None and (
            target_config.tenant_id != tenant_id or target_config.agent_id != target_agent_id
        ):
            return AccessDecision(False, "target_config_mismatch")
        effective_enabled = target_config.sharing_enabled if target_config is not None else sharing_enabled
        if not effective_enabled:
            return AccessDecision(False, "sharing_disabled")

        now_utc = _ensure_aware(now or _now_utc())
        rows = self._read(
                """SELECT grant_id, expires_at, revoked_at FROM sharing_grants
                   WHERE tenant_id=? AND end_user_id=? AND profile_id=?
                     AND source_agent_id=? AND target_agent_id=?
                     AND data_category=? AND purpose=? AND consent_scope=?
                   ORDER BY granted_at DESC""",
                (
                    tenant_id,
                    end_user_id,
                    profile_id,
                    source_agent_id,
                    target_agent_id,
                    data_category,
                    purpose,
                    consent_scope,
                ), tenant_id)

        if not rows:
            return AccessDecision(False, "no_matching_grant")

        for row in rows:
            if row["revoked_at"] is not None:
                continue
            if row["expires_at"] is not None:
                exp = _ensure_aware(datetime.fromisoformat(row["expires_at"]))
                if now_utc >= exp:
                    continue
            return AccessDecision(True, "authorized", grant_id=row["grant_id"])

        return AccessDecision(False, "grant_revoked_or_expired")

    def resolve_shared_references(
        self,
        *,
        tenant_id: str,
        end_user_id: str,
        profile_id: str,
        source_agent_id: str,
        target_agent_id: str,
        data_category: str,
        purpose: str,
        consent_scope: str,
        resolver: Callable[[str, str, str, str], str | None],
        is_blocked: Callable[[str, str, str, str | None], bool] | None = None,
        sharing_enabled: bool = False,
        target_config: EffectiveConfig | None = None,
        source_config: EffectiveConfig | None = None,
        target_tenant_id: str | None = None,
        now: datetime | None = None,
    ) -> list[SharedItem]:
        """Resolve live shared references for prompt build; zero stale copies."""
        decision = self.check_access(
            tenant_id=tenant_id,
            end_user_id=end_user_id,
            profile_id=profile_id,
            source_agent_id=source_agent_id,
            target_agent_id=target_agent_id,
            data_category=data_category,
            purpose=purpose,
            consent_scope=consent_scope,
            target_tenant_id=target_tenant_id,
            sharing_enabled=sharing_enabled,
            target_config=target_config,
            source_config=source_config,
            now=now,
        )
        if not decision.allowed or not decision.grant_id:
            return []

        rows = self._read(
            """SELECT * FROM memory_references
               WHERE tenant_id=? AND end_user_id=? AND profile_id=?
                 AND source_agent_id=? AND data_category=?
               ORDER BY created_at ASC""",
            (tenant_id, end_user_id, profile_id, source_agent_id, data_category), tenant_id)

        out: list[SharedItem] = []
        for row in rows:
            content = resolver(tenant_id, end_user_id, source_agent_id, row["source_memory_id"])
            if content is None:
                continue
            if is_blocked is not None and is_blocked(tenant_id, end_user_id, row["source_memory_id"], content):
                continue
            out.append(
                SharedItem(
                    ref_id=row["ref_id"],
                    source_agent_id=source_agent_id,
                    source_memory_id=row["source_memory_id"],
                    data_category=row["data_category"],
                    content=content,
                    grant_id=decision.grant_id,
                )
            )
        return out
