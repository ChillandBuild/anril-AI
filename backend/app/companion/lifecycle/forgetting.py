"""Forgetting, suppression, correction, bulk erasure, confirmation tokens, and anti-resurrection.

Five distinct actions:
- `suppress` ("don't mention this")
- `forget_fact` ("forget this")
- `correct` ("that is wrong")
- `erase_all` ("forget everything") — requires scoped, expiring confirmation token
- `delete_chat_history` ("delete my chat history") — requires scoped, expiring confirmation token

Key guarantees:
- Ambiguous target detection returns `needs_clarification` without deleting anything.
- Minimal deletion markers store ONLY sha256 hashes + cutoff timestamp + action_kind (ZERO plaintext).
- Anti-resurrection blocks old chat, summaries, queued jobs, caches, shared copies, imports,
  rebuilds, and restored backups.
- Reports `verified` ONLY after adapter verification succeeds; failures record `pending`/`failed`
  for safe retry and NEVER claim success.
- Always active even when `memory_enabled=False` or budget is zero.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal, Protocol

from app.companion import release_b_pg

ActionKind = Literal["suppress", "forget_fact", "correct", "erase_all", "delete_chat_history"]
ACTION_KINDS: tuple[ActionKind, ...] = (
    "suppress",
    "forget_fact",
    "correct",
    "erase_all",
    "delete_chat_history",
)
BULK_ACTIONS: frozenset[str] = frozenset({"erase_all", "delete_chat_history"})

ResurrectionSource = Literal[
    "old_chat",
    "summary",
    "queued_job",
    "cache",
    "shared_copy",
    "import",
    "rebuild",
    "restored_backup",
]
RESURRECTION_SOURCES: tuple[ResurrectionSource, ...] = (
    "old_chat",
    "summary",
    "queued_job",
    "cache",
    "shared_copy",
    "import",
    "rebuild",
    "restored_backup",
)

MarkerStatus = Literal["pending", "failed", "verified"]
ForgetOutcome = Literal["verified", "pending", "failed", "needs_clarification", "confirmation_required"]

_WS_RE = re.compile(r"\s+")
_VAGUE_TARGETS = frozenset({
    "", "it", "that", "this", "that thing", "this thing", "something", "stuff",
    "athu", "adhu", "adhai", "idhu", "அது", "அதை", "இது",
})
_CHAT_HISTORY_SOURCES = frozenset({
    "old_chat", "summary", "queued_job", "restored_backup", "import", "rebuild",
})


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_aware(dt: datetime) -> datetime:
    if dt.utcoffset() is None:
        raise ValueError("Timezone-aware datetime is required")
    return dt.astimezone(timezone.utc)


def hash_content(text: str) -> str:
    """Normalized SHA-256 digest of text; used instead of retaining forgotten plaintext."""
    normalized = _WS_RE.sub(" ", (text or "").strip().lower())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def hash_ref(ref_id: str) -> str:
    return hashlib.sha256((ref_id or "").strip().encode("utf-8")).hexdigest()


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


class StorageAdapter(Protocol):
    """Adapter contract for deleting and verifying absence in downstream storage."""

    def delete_target(
        self,
        tenant_id: str,
        end_user_id: str,
        action_kind: ActionKind,
        *,
        target_id: str | None,
        content_hash: str | None,
        cutoff_at: str,
        replacement_text: str | None,
    ) -> bool:
        ...

    def verify_absent(
        self,
        tenant_id: str,
        end_user_id: str,
        action_kind: ActionKind,
        *,
        target_id: str | None,
        content_hash: str | None,
        cutoff_at: str,
    ) -> bool:
        ...


@dataclass(frozen=True)
class ClarificationResult:
    needs_clarification: bool
    reason: str | None
    candidate_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ConfirmationToken:
    token: str  # returned once at issue time; only SHA-256 hash is stored
    tenant_id: str
    end_user_id: str
    action_kind: ActionKind
    actor_id: str
    expires_at: str


@dataclass(frozen=True)
class DeletionMarker:
    """Minimal marker with NO forgotten fact plaintext."""

    marker_id: str
    tenant_id: str
    end_user_id: str
    action_kind: ActionKind
    content_hash: str | None
    target_ref_hash: str | None
    cutoff_at: str
    status: MarkerStatus
    attempts: int
    last_error_type: str | None
    created_at: str
    verified_at: str | None
    agent_id: str | None = None


@dataclass(frozen=True)
class BlockDecision:
    blocked: bool
    reason: str | None
    marker_id: str | None = None
    action_kind: str | None = None


@dataclass(frozen=True)
class ForgetResult:
    status: ForgetOutcome
    action_kind: ActionKind
    marker_id: str | None = None
    reason: str | None = None
    candidate_ids: tuple[str, ...] = ()
    error_type: str | None = None


def detect_ambiguity(
    target_description: str,
    candidates: list[dict[str, str]] | None = None,
    *,
    target_id: str | None = None,
) -> ClarificationResult:
    """Detect vague or multi-match targets so we ask instead of guessing/deleting wrong data."""
    if target_id:
        return ClarificationResult(False, None, ())

    normalized = _WS_RE.sub(" ", (target_description or "").strip().lower())
    if normalized in _VAGUE_TARGETS:
        c_ids = tuple(str(c["id"]) for c in (candidates or []) if "id" in c)
        return ClarificationResult(True, "vague_target", c_ids)

    if candidates is not None:
        matches = [
            str(c["id"])
            for c in candidates
            if "id" in c and normalized in _WS_RE.sub(" ", (c.get("text") or "").strip().lower())
        ]
        if len(matches) > 1:
            return ClarificationResult(True, "multiple_matching_targets", tuple(matches))
        if len(matches) == 0 and len(candidates) > 0:
            return ClarificationResult(True, "no_exact_match", tuple(str(c["id"]) for c in candidates if "id" in c))

    return ClarificationResult(False, None, ())


def ensure_marker_agent_id(conn: sqlite3.Connection) -> None:
    """Read and restore forgetting databases created before agent-scoped deletion markers."""
    if "agent_id" not in {row[1] for row in conn.execute("PRAGMA table_info(deletion_markers)")}:
        conn.execute("ALTER TABLE deletion_markers ADD COLUMN agent_id TEXT")


class ForgettingStore:
    """SQLite-backed store for minimal deletion markers and scoped confirmation tokens."""

    def __init__(self, path: "str | Path | release_b_pg.PgTarget" = ":memory:"):
        self._lock = threading.RLock()
        self._pg = isinstance(path, release_b_pg.PgTarget)
        if self._pg:
            # Postgres: the tables come from DRAFT_release_b_postgres_40_lifecycle.sql, nothing is created here.
            self._db = self._conn = release_b_pg.open_db(path)
            return
        release_b_pg.require_local_allowed("ForgettingStore")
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
            CREATE TABLE IF NOT EXISTS deletion_markers (
                marker_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                end_user_id TEXT NOT NULL,
                action_kind TEXT NOT NULL,
                content_hash TEXT,
                target_ref_hash TEXT,
                cutoff_at TEXT NOT NULL,
                status TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error_type TEXT,
                created_at TEXT NOT NULL,
                verified_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_markers_user
                ON deletion_markers (tenant_id, end_user_id, action_kind);
            CREATE TABLE IF NOT EXISTS bulk_confirmation_tokens (
                token_hash TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                end_user_id TEXT NOT NULL,
                action_kind TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                consumed_at TEXT
            );
            """
        )
        ensure_marker_agent_id(self._conn)

    @contextmanager
    def _tx(self, tenant: str | None = None, lock: str | None = None):
        """One write transaction. SQLite: BEGIN IMMEDIATE. Postgres: a real transaction, tenant-scoped by RLS
        when the caller names its tenant."""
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

    def issue_confirmation_token(
        self,
        *,
        tenant_id: str,
        end_user_id: str,
        action_kind: ActionKind,
        actor_id: str,
        ttl_seconds: int = 300,
        now: datetime | None = None,
    ) -> ConfirmationToken:
        if action_kind not in BULK_ACTIONS:
            raise ValueError(f"Confirmation tokens apply only to bulk actions: {sorted(BULK_ACTIONS)}")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        if not all((tenant_id, end_user_id, actor_id)):
            raise ValueError("tenant_id, end_user_id, and actor_id are required")

        issued = _ensure_aware(now or _now_utc())
        expires = (issued + timedelta(seconds=ttl_seconds)).isoformat()
        raw = f"cfm_{secrets.token_urlsafe(32)}"
        digest = _hash_token(raw)
        with self._tx(tenant_id) as conn:
            conn.execute(
                """INSERT INTO bulk_confirmation_tokens
                   (token_hash, tenant_id, end_user_id, action_kind, actor_id, expires_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (digest, tenant_id, end_user_id, action_kind, actor_id, expires),
            )
        return ConfirmationToken(
            token=raw,
            tenant_id=tenant_id,
            end_user_id=end_user_id,
            action_kind=action_kind,
            actor_id=actor_id,
            expires_at=expires,
        )

    def consume_confirmation_token(
        self,
        *,
        raw_token: str | None,
        tenant_id: str,
        end_user_id: str,
        action_kind: ActionKind,
        actor_id: str,
        now: datetime | None = None,
    ) -> tuple[bool, str | None]:
        if not raw_token:
            return False, "missing_confirmation_token"
        digest = _hash_token(raw_token)
        now_utc = _ensure_aware(now or _now_utc())
        # The token's tenant is not known until it is read, so its row is locked (FOR UPDATE) instead: two
        # servers consuming the same token at once cannot both succeed.
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM bulk_confirmation_tokens WHERE token_hash=?" + (" FOR UPDATE" if self._pg else ""),
                (digest,),
            ).fetchone()
            if row is None:
                return False, "invalid_confirmation_token"
            if not hmac.compare_digest(row["token_hash"], digest):
                return False, "invalid_confirmation_token"
            if row["consumed_at"] is not None:
                return False, "confirmation_token_already_used"
            if (
                row["tenant_id"] != tenant_id
                or row["end_user_id"] != end_user_id
                or row["action_kind"] != action_kind
                or row["actor_id"] != actor_id
            ):
                return False, "confirmation_token_scope_mismatch"
            expires = _ensure_aware(datetime.fromisoformat(row["expires_at"]))
            if now_utc >= expires:
                return False, "confirmation_token_expired"
            conn.execute(
                "UPDATE bulk_confirmation_tokens SET consumed_at=? WHERE token_hash=?",
                (now_utc.isoformat(), digest),
            )
            return True, None

    def create_marker(
        self,
        *,
        tenant_id: str,
        end_user_id: str,
        action_kind: ActionKind,
        content_hash: str | None,
        target_ref_hash: str | None,
        cutoff_at: str,
        now: datetime | None = None,
        agent_id: str | None = None,
    ) -> DeletionMarker:
        marker_id = f"dm_{secrets.token_urlsafe(12)}"
        ts = _ensure_aware(now or _now_utc()).isoformat()
        with self._tx(tenant_id) as conn:
            conn.execute(
                """INSERT INTO deletion_markers (
                    marker_id, tenant_id, end_user_id, action_kind,
                    content_hash, target_ref_hash, cutoff_at,
                    status, attempts, last_error_type, created_at, verified_at, agent_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', 0, NULL, ?, NULL, ?)""",
                (marker_id, tenant_id, end_user_id, action_kind, content_hash, target_ref_hash, cutoff_at, ts, agent_id),
            )
            row = conn.execute("SELECT * FROM deletion_markers WHERE marker_id=?", (marker_id,)).fetchone()
        return DeletionMarker(**dict(row))

    def update_marker_status(
        self,
        marker_id: str,
        *,
        status: MarkerStatus,
        error_type: str | None = None,
        verified_at: str | None = None,
    ) -> DeletionMarker:
        with self._tx() as conn:
            conn.execute(
                """UPDATE deletion_markers
                   SET status=?, attempts=attempts+1, last_error_type=?, verified_at=?
                   WHERE marker_id=?""",
                (status, error_type, verified_at, marker_id),
            )
            row = conn.execute("SELECT * FROM deletion_markers WHERE marker_id=?", (marker_id,)).fetchone()
        return DeletionMarker(**dict(row))

    def memory_write_cutoff(self, tenant_id: str, agent_id: str, end_user_id: str) -> float | None:
        """The latest single-memory owner delete for this person and character."""
        rows = self._read(
            "SELECT cutoff_at FROM deletion_markers "
            "WHERE tenant_id=? AND end_user_id=? AND agent_id=? AND action_kind='forget_fact'",
            (tenant_id, end_user_id, agent_id), tenant_id)
        return max((_ensure_aware(datetime.fromisoformat(r["cutoff_at"])).timestamp() for r in rows), default=None)

    def list_markers(self, tenant_id: str, end_user_id: str) -> list[DeletionMarker]:
        rows = self._read(
            "SELECT * FROM deletion_markers WHERE tenant_id=? AND end_user_id=? ORDER BY created_at ASC",
            (tenant_id, end_user_id), tenant_id)
        return [DeletionMarker(**dict(r)) for r in rows]

    def list_pending_or_failed(self, tenant_id: str | None = None) -> list[DeletionMarker]:
        if tenant_id is not None:
            rows = self._read(
                "SELECT * FROM deletion_markers WHERE tenant_id=? AND status IN ('pending', 'failed') ORDER BY created_at ASC",
                (tenant_id,), tenant_id)
        else:
            rows = self._read(
                "SELECT * FROM deletion_markers WHERE status IN ('pending', 'failed') ORDER BY created_at ASC", ())
        return [DeletionMarker(**dict(r)) for r in rows]

    def is_blocked(
        self,
        tenant_id: str,
        end_user_id: str,
        *,
        source: ResurrectionSource,
        text: str | None = None,
        target_id: str | None = None,
        item_timestamp: datetime | None = None,
    ) -> BlockDecision:
        """Anti-resurrection gate checked across old chat, summaries, queues, caches, shared copies, imports, rebuilds, backups."""
        if source not in RESURRECTION_SOURCES:
            raise ValueError(f"Unknown resurrection source: {source!r}")

        c_hash = hash_content(text) if text is not None else None
        t_hash = hash_ref(target_id) if target_id is not None else None
        item_utc = _ensure_aware(item_timestamp) if item_timestamp is not None else None

        rows = self._read(
            "SELECT marker_id, action_kind, content_hash, target_ref_hash, cutoff_at FROM deletion_markers WHERE tenant_id=? AND end_user_id=?",
            (tenant_id, end_user_id), tenant_id)
        for row in rows:
            kind = row["action_kind"]
            if kind in ("forget_fact", "correct", "suppress"):
                if c_hash and row["content_hash"] and hmac.compare_digest(c_hash, row["content_hash"]):
                    return BlockDecision(True, f"blocked_by_{kind}_hash", row["marker_id"], kind)
                if t_hash and row["target_ref_hash"] and hmac.compare_digest(t_hash, row["target_ref_hash"]):
                    return BlockDecision(True, f"blocked_by_{kind}_ref", row["marker_id"], kind)
            elif kind == "erase_all":
                cutoff = _ensure_aware(datetime.fromisoformat(row["cutoff_at"]))
                if item_utc is None or item_utc <= cutoff:
                    return BlockDecision(True, "blocked_by_erase_all", row["marker_id"], kind)
            elif kind == "delete_chat_history" and source in _CHAT_HISTORY_SOURCES:
                cutoff = _ensure_aware(datetime.fromisoformat(row["cutoff_at"]))
                if item_utc is None or item_utc <= cutoff:
                    return BlockDecision(True, "blocked_by_delete_chat_history", row["marker_id"], kind)

        return BlockDecision(False, None)

    def filter_items(
        self,
        tenant_id: str,
        end_user_id: str,
        items: list[dict],
        *,
        source: ResurrectionSource,
        text_key: str = "text",
        id_key: str = "id",
        timestamp_key: str = "timestamp",
    ) -> list[dict]:
        """Strip any items blocked by deletion/suppression/erasure markers."""
        kept: list[dict] = []
        for item in items:
            raw_ts = item.get(timestamp_key)
            ts = _ensure_aware(datetime.fromisoformat(raw_ts)) if isinstance(raw_ts, str) else raw_ts
            decision = self.is_blocked(
                tenant_id,
                end_user_id,
                source=source,
                text=item.get(text_key),
                target_id=item.get(id_key),
                item_timestamp=ts,
            )
            if not decision.blocked:
                kept.append(item)
        return kept


class ForgettingService:
    """Executes the 5 forgetting actions regardless of `memory_enabled` or budget."""

    def __init__(self, store: ForgettingStore | None = None):
        self.store = store or ForgettingStore()

    def execute(
        self,
        *,
        tenant_id: str,
        end_user_id: str,
        actor_id: str,
        action_kind: ActionKind,
        adapter: StorageAdapter,
        target_text: str | None = None,
        target_id: str | None = None,
        candidates: list[dict[str, str]] | None = None,
        replacement_text: str | None = None,
        confirmation_token: str | None = None,
        now: datetime | None = None,
    ) -> ForgetResult:
        """Run a forgetting action. Explicitly does NOT gate on `memory_enabled` or budget."""
        if action_kind not in ACTION_KINDS:
            raise ValueError(f"Unknown action_kind: {action_kind!r}")

        now_utc = _ensure_aware(now or _now_utc())
        cutoff = now_utc.isoformat()

        if action_kind in BULK_ACTIONS:
            ok, reason = self.store.consume_confirmation_token(
                raw_token=confirmation_token,
                tenant_id=tenant_id,
                end_user_id=end_user_id,
                action_kind=action_kind,
                actor_id=actor_id,
                now=now_utc,
            )
            if not ok:
                return ForgetResult(
                    status="confirmation_required",
                    action_kind=action_kind,
                    reason=reason,
                )
            content_hash = None
            target_ref_hash = None
        else:
            clarification = detect_ambiguity(
                target_text or "",
                candidates,
                target_id=target_id,
            )
            if clarification.needs_clarification:
                return ForgetResult(
                    status="needs_clarification",
                    action_kind=action_kind,
                    reason=clarification.reason,
                    candidate_ids=clarification.candidate_ids,
                )
            content_hash = hash_content(target_text) if target_text else None
            target_ref_hash = hash_ref(target_id) if target_id else None

        marker = self.store.create_marker(
            tenant_id=tenant_id,
            end_user_id=end_user_id,
            action_kind=action_kind,
            content_hash=content_hash,
            target_ref_hash=target_ref_hash,
            cutoff_at=cutoff,
            now=now_utc,
        )
        return self._run_adapter_and_verify(
            marker,
            adapter,
            target_id=target_id,
            replacement_text=replacement_text,
            now=now_utc,
        )

    def _run_adapter_and_verify(
        self,
        marker: DeletionMarker,
        adapter: StorageAdapter,
        *,
        target_id: str | None = None,
        replacement_text: str | None = None,
        now: datetime | None = None,
    ) -> ForgetResult:
        try:
            deleted = adapter.delete_target(
                marker.tenant_id,
                marker.end_user_id,
                marker.action_kind,
                target_id=target_id,
                content_hash=marker.content_hash,
                cutoff_at=marker.cutoff_at,
                replacement_text=replacement_text,
            )
        except Exception as exc:
            err = type(exc).__name__
            self.store.update_marker_status(marker.marker_id, status="failed", error_type=err)
            return ForgetResult(
                status="failed",
                action_kind=marker.action_kind,
                marker_id=marker.marker_id,
                reason="storage_delete_exception",
                error_type=err,
            )

        if not deleted:
            self.store.update_marker_status(marker.marker_id, status="failed", error_type="DeleteReturnedFalse")
            return ForgetResult(
                status="failed",
                action_kind=marker.action_kind,
                marker_id=marker.marker_id,
                reason="storage_delete_failed",
                error_type="DeleteReturnedFalse",
            )

        try:
            absent = adapter.verify_absent(
                marker.tenant_id,
                marker.end_user_id,
                marker.action_kind,
                target_id=target_id,
                content_hash=marker.content_hash,
                cutoff_at=marker.cutoff_at,
            )
        except Exception as exc:
            err = type(exc).__name__
            self.store.update_marker_status(marker.marker_id, status="pending", error_type=err)
            return ForgetResult(
                status="pending",
                action_kind=marker.action_kind,
                marker_id=marker.marker_id,
                reason="verification_exception",
                error_type=err,
            )

        if not absent:
            self.store.update_marker_status(marker.marker_id, status="pending", error_type="VerifyNotAbsent")
            return ForgetResult(
                status="pending",
                action_kind=marker.action_kind,
                marker_id=marker.marker_id,
                reason="verification_pending",
                error_type="VerifyNotAbsent",
            )

        verified_at = _ensure_aware(now or _now_utc()).isoformat()
        self.store.update_marker_status(marker.marker_id, status="verified", verified_at=verified_at)
        return ForgetResult(
            status="verified",
            action_kind=marker.action_kind,
            marker_id=marker.marker_id,
            reason="verified_absent",
        )

    def retry_pending(
        self,
        adapter: StorageAdapter,
        *,
        tenant_id: str | None = None,
        now: datetime | None = None,
    ) -> list[ForgetResult]:
        """Safely retry pending/failed markers using hashes and cutoffs only (zero plaintext)."""
        results: list[ForgetResult] = []
        for marker in self.store.list_pending_or_failed(tenant_id=tenant_id):
            results.append(self._run_adapter_and_verify(marker, adapter, target_id=None, now=now))
        return results
