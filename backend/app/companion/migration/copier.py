"""Snapshot copier, isolated namespace store, checkpoint resume, and delta reconciliation.

Guarantees:
- Copies into an isolated namespace `migration_{migration_id}_{agent_id}` while the source
  engine keeps serving undisturbed.
- Never uses full transcript re-extraction as an unannounced shortcut.
- Requires explicit `paid_import_approved=True` before invoking any embedder or writer callback.
- Idempotent, checkpointed copy carrying over dates (`observation_at`, `effective_at`),
  confidence/certainty, history, source links, and consent scope while excluding deleted,
  suppressed, and expired records.
- Captures and reconciles delta events (new facts, corrections, deletions, suppressions)
  that arrive during copy without resurrecting deleted facts.
"""

from __future__ import annotations

import os
import json
import math
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal, Sequence

from .. import release_b_pg
from ..release_b_pg import PgTarget
from ._pgstore import PgConnection
from .planner import (
    MemoryRecord,
    MigrationPlan,
    build_target_namespace,
    normalize_text,
    now_iso,
    parse_iso,
)

EmbedderFn = Callable[[MemoryRecord], Sequence[float]]
WriterFn = Callable[[str, MemoryRecord], None]


class PaidImportApprovalRequiredError(PermissionError):
    """Raised when an operation would invoke a paid embedder/writer without explicit approval."""


class TranscriptReextractionBlockedError(RuntimeError):
    """Raised when full transcript re-extraction is attempted as an unannounced shortcut."""


class SnapshotPurgedError(RuntimeError):
    """Raised when accessing or rolling back to a namespace whose snapshot has been purged."""


class CopyInterruptedError(RuntimeError):
    """Raised when a copy run is intentionally or externally interrupted after checkpointing."""


@dataclass(frozen=True)
class DeltaEvent:
    seq: int
    tenant_id: str
    agent_id: str
    client_id: str
    event_type: Literal["upsert", "correction", "delete", "suppress"]
    record_id: str
    record: MemoryRecord | None = None
    reason: str = ""
    created_at: str = field(default_factory=now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "tenant_id": self.tenant_id,
            "agent_id": self.agent_id,
            "client_id": self.client_id,
            "event_type": self.event_type,
            "record_id": self.record_id,
            "record": self.record.to_dict() if self.record else None,
            "reason": self.reason,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class CopyCheckpoint:
    migration_id: str
    tenant_id: str
    agent_id: str
    source_namespace: str
    target_namespace: str
    copied_ids: tuple[str, ...] = ()
    skipped_ids: tuple[str, ...] = ()
    failed_ids: dict[str, str] = field(default_factory=dict)
    snapshot_seq: int = 0
    last_delta_seq: int = 0
    embedding_calls_made: int = 0
    status: Literal["in_progress", "interrupted", "partial_failure", "completed"] = "in_progress"
    updated_at: str = field(default_factory=now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "migration_id": self.migration_id,
            "tenant_id": self.tenant_id,
            "agent_id": self.agent_id,
            "source_namespace": self.source_namespace,
            "target_namespace": self.target_namespace,
            "copied_ids": list(self.copied_ids),
            "skipped_ids": list(self.skipped_ids),
            "failed_ids": dict(self.failed_ids),
            "snapshot_seq": self.snapshot_seq,
            "last_delta_seq": self.last_delta_seq,
            "embedding_calls_made": self.embedding_calls_made,
            "status": self.status,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class CopyResult:
    migration_id: str
    source_namespace: str
    target_namespace: str
    status: str
    copied_now: tuple[str, ...]
    skipped_already_copied: tuple[str, ...]
    excluded_ids: tuple[str, ...]
    failed: dict[str, str]
    embedding_calls_this_run: int
    checkpoint: CopyCheckpoint


@dataclass(frozen=True)
class DeltaReconcileResult:
    migration_id: str
    target_namespace: str
    applied_seqs: tuple[int, ...]
    upserted_ids: tuple[str, ...]
    corrected_ids: tuple[str, ...]
    deleted_ids: tuple[str, ...]
    suppressed_ids: tuple[str, ...]
    blocked_resurrection_ids: tuple[str, ...]
    embedding_calls_this_run: int
    last_delta_seq: int


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


class EngineNamespaceStore:
    """Durable SQLite-backed store with isolated per-engine / per-migration namespaces.

    Works with `:memory:` or a file path so restart/reload persistence can be verified offline.
    """

    def __init__(self, path: str | Path = ":memory:"):
        self._lock = threading.RLock()
        self._pg: PgConnection | None = None
        if isinstance(path, PgTarget):
            self._pg, self._path = PgConnection(path, "namespaces"), f"postgres:{path.schema}"
            self._target, self._conn = path, self._pg
            return
        self._target = None
        if not isinstance(path, (str, os.PathLike)):
            raise TypeError(f"EngineNamespaceStore path must be a str or PathLike, got {type(path).__name__}")
        self._path = str(path)
        if self._path == ":memory:":
            self._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        else:
            release_b_pg.require_local_allowed("EngineNamespaceStore")
            p = Path(self._path)
            p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(p), check_same_thread=False, isolation_level=None)
            try:
                p.chmod(0o600)
            except OSError:
                pass
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    @property
    def path(self) -> "str | PgTarget":
        return self._target if self._target is not None else self._path

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                PRAGMA foreign_keys = ON;
                PRAGMA secure_delete = ON;
                CREATE TABLE IF NOT EXISTS memory_records (
                    namespace TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    client_id TEXT NOT NULL,
                    record_id TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY (namespace, tenant_id, agent_id, record_id)
                );
                CREATE TABLE IF NOT EXISTS deletion_tombstones (
                    namespace TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    record_id TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    deleted_at TEXT NOT NULL,
                    PRIMARY KEY (namespace, tenant_id, agent_id, record_id)
                );
                CREATE TABLE IF NOT EXISTS delta_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_namespace TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    client_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    record_id TEXT NOT NULL,
                    payload TEXT,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS migration_checkpoints (
                    migration_id TEXT PRIMARY KEY,
                    payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS purged_namespaces (
                    namespace TEXT PRIMARY KEY,
                    purged_at TEXT NOT NULL,
                    purged_by TEXT NOT NULL,
                    reason TEXT NOT NULL
                );
                """
            )

    @contextmanager
    def _tx(self):
        if self._pg is not None:
            with self._lock, self._pg.tx() as tx:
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

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def is_purged(self, namespace: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM purged_namespaces WHERE namespace = ?", (namespace,)
            ).fetchone()
            return row is not None

    def _assert_not_purged(self, conn: sqlite3.Connection, namespace: str) -> None:
        row = conn.execute(
            "SELECT purged_at FROM purged_namespaces WHERE namespace = ?", (namespace,)
        ).fetchone()
        if row is not None:
            raise SnapshotPurgedError(f"Namespace {namespace!r} was purged at {row['purged_at']}")

    def has_tombstone(self, namespace: str, tenant_id: str, agent_id: str, record_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                """SELECT 1 FROM deletion_tombstones
                   WHERE namespace = ? AND tenant_id = ? AND agent_id = ? AND record_id = ?""",
                (namespace, tenant_id, agent_id, record_id),
            ).fetchone()
            return row is not None

    def list_tombstones(self, namespace: str, tenant_id: str, agent_id: str) -> dict[str, dict[str, str]]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT record_id, reason, deleted_at FROM deletion_tombstones
                   WHERE namespace = ? AND tenant_id = ? AND agent_id = ?""",
                (namespace, tenant_id, agent_id),
            ).fetchall()
            return {
                r["record_id"]: {"reason": r["reason"], "deleted_at": r["deleted_at"]}
                for r in rows
            }

    def put_record(
        self,
        namespace: str,
        record: MemoryRecord,
        *,
        allow_resurrect: bool = False,
    ) -> bool:
        """Insert or update a record in a namespace.

        Returns False (no-op) if a deletion tombstone exists and `allow_resurrect` is False.
        If `record.deleted` is True, writes a tombstone and deletes any active row.
        """
        with self._tx() as conn:
            self._assert_not_purged(conn, namespace)
            if record.deleted:
                conn.execute(
                    """INSERT INTO deletion_tombstones
                       (namespace, tenant_id, agent_id, record_id, reason, deleted_at)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT (namespace, tenant_id, agent_id, record_id)
                       DO UPDATE SET reason = excluded.reason, deleted_at = excluded.deleted_at""",
                    (namespace, record.tenant_id, record.agent_id, record.record_id, "record_deleted", record.updated_at),
                )
                conn.execute(
                    """DELETE FROM memory_records
                       WHERE namespace = ? AND tenant_id = ? AND agent_id = ? AND record_id = ?""",
                    (namespace, record.tenant_id, record.agent_id, record.record_id),
                )
                return False

            if not allow_resurrect:
                tomb = conn.execute(
                    """SELECT 1 FROM deletion_tombstones
                       WHERE namespace = ? AND tenant_id = ? AND agent_id = ? AND record_id = ?""",
                    (namespace, record.tenant_id, record.agent_id, record.record_id),
                ).fetchone()
                if tomb is not None:
                    return False

            conn.execute(
                """INSERT INTO memory_records (namespace, tenant_id, agent_id, client_id, record_id, payload)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(namespace, tenant_id, agent_id, record_id)
                   DO UPDATE SET client_id=excluded.client_id, payload=excluded.payload""",
                (
                    namespace,
                    record.tenant_id,
                    record.agent_id,
                    record.client_id,
                    record.record_id,
                    json.dumps(record.to_dict()),
                ),
            )
            return True

    def delete_record(
        self,
        namespace: str,
        tenant_id: str,
        agent_id: str,
        record_id: str,
        *,
        reason: str = "user_erasure",
        deleted_at: str | None = None,
    ) -> None:
        ts = deleted_at or now_iso()
        with self._tx() as conn:
            self._assert_not_purged(conn, namespace)
            conn.execute(
                """INSERT INTO deletion_tombstones
                   (namespace, tenant_id, agent_id, record_id, reason, deleted_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT (namespace, tenant_id, agent_id, record_id)
                       DO UPDATE SET reason = excluded.reason, deleted_at = excluded.deleted_at""",
                (namespace, tenant_id, agent_id, record_id, reason, ts),
            )
            conn.execute(
                """DELETE FROM memory_records
                   WHERE namespace = ? AND tenant_id = ? AND agent_id = ? AND record_id = ?""",
                (namespace, tenant_id, agent_id, record_id),
            )

    def get_record(self, namespace: str, tenant_id: str, agent_id: str, record_id: str) -> MemoryRecord | None:
        with self._lock:
            row = self._conn.execute(
                """SELECT payload FROM memory_records
                   WHERE namespace = ? AND tenant_id = ? AND agent_id = ? AND record_id = ?""",
                (namespace, tenant_id, agent_id, record_id),
            ).fetchone()
            return MemoryRecord.from_dict(json.loads(row["payload"])) if row else None

    def list_records(
        self,
        namespace: str,
        tenant_id: str,
        agent_id: str,
        *,
        client_id: str | None = None,
        include_excluded: bool = False,
        at_iso: str | None = None,
    ) -> list[MemoryRecord]:
        with self._lock:
            if client_id is not None:
                rows = self._conn.execute(
                    """SELECT payload FROM memory_records
                       WHERE namespace = ? AND tenant_id = ? AND agent_id = ? AND client_id = ?
                       ORDER BY record_id""",
                    (namespace, tenant_id, agent_id, client_id),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """SELECT payload FROM memory_records
                       WHERE namespace = ? AND tenant_id = ? AND agent_id = ?
                       ORDER BY record_id""",
                    (namespace, tenant_id, agent_id),
                ).fetchall()
        check_iso = at_iso or now_iso()
        records = [MemoryRecord.from_dict(json.loads(r["payload"])) for r in rows]
        if include_excluded:
            return records
        return [r for r in records if r.exclusion_reason(check_iso) is None]

    def list_clients(self, namespace: str, tenant_id: str, agent_id: str) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT DISTINCT client_id FROM memory_records
                   WHERE namespace = ? AND tenant_id = ? AND agent_id = ?
                   ORDER BY client_id""",
                (namespace, tenant_id, agent_id),
            ).fetchall()
            return [r["client_id"] for r in rows]

    def latest_delta_seq(self, source_namespace: str, tenant_id: str, agent_id: str) -> int:
        with self._lock:
            row = self._conn.execute(
                """SELECT COALESCE(MAX(seq), 0) AS max_seq FROM delta_events
                   WHERE source_namespace = ? AND tenant_id = ? AND agent_id = ?""",
                (source_namespace, tenant_id, agent_id),
            ).fetchone()
            return int(row["max_seq"]) if row else 0

    def record_delta(
        self,
        source_namespace: str,
        *,
        tenant_id: str,
        agent_id: str,
        client_id: str,
        event_type: Literal["upsert", "correction", "delete", "suppress"],
        record_id: str,
        record: MemoryRecord | None = None,
        reason: str = "",
        created_at: str | None = None,
        apply_to_source: bool = True,
    ) -> DeltaEvent:
        """Append a live delta event arriving during migration (optionally applying to live source)."""
        ts = created_at or now_iso()
        if event_type in ("upsert", "correction") and record is None:
            raise ValueError(f"Delta event {event_type!r} requires a record payload")
        if record is not None and (record.tenant_id != tenant_id or record.agent_id != agent_id):
            raise ValueError("Delta record tenant_id/agent_id must match event scope")

        with self._tx() as conn:
            self._assert_not_purged(conn, source_namespace)
            if apply_to_source:
                if event_type == "delete":
                    conn.execute(
                        """INSERT INTO deletion_tombstones
                           (namespace, tenant_id, agent_id, record_id, reason, deleted_at)
                           VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT (namespace, tenant_id, agent_id, record_id)
                       DO UPDATE SET reason = excluded.reason, deleted_at = excluded.deleted_at""",
                        (source_namespace, tenant_id, agent_id, record_id, reason or "delta_delete", ts),
                    )
                    conn.execute(
                        """DELETE FROM memory_records
                           WHERE namespace = ? AND tenant_id = ? AND agent_id = ? AND record_id = ?""",
                        (source_namespace, tenant_id, agent_id, record_id),
                    )
                elif event_type == "suppress":
                    row = conn.execute(
                        """SELECT payload FROM memory_records
                           WHERE namespace = ? AND tenant_id = ? AND agent_id = ? AND record_id = ?""",
                        (source_namespace, tenant_id, agent_id, record_id),
                    ).fetchone()
                    if row:
                        data = json.loads(row["payload"])
                        data["suppressed"] = True
                        data["updated_at"] = ts
                        conn.execute(
                            """UPDATE memory_records SET payload = ?
                               WHERE namespace = ? AND tenant_id = ? AND agent_id = ? AND record_id = ?""",
                            (json.dumps(data), source_namespace, tenant_id, agent_id, record_id),
                        )
                elif record is not None:
                    tomb = conn.execute(
                        """SELECT 1 FROM deletion_tombstones
                           WHERE namespace = ? AND tenant_id = ? AND agent_id = ? AND record_id = ?""",
                        (source_namespace, tenant_id, agent_id, record_id),
                    ).fetchone()
                    if tomb is None:
                        conn.execute(
                            """INSERT INTO memory_records
                               (namespace, tenant_id, agent_id, client_id, record_id, payload)
                               VALUES (?, ?, ?, ?, ?, ?)
                               ON CONFLICT(namespace, tenant_id, agent_id, record_id)
                               DO UPDATE SET client_id=excluded.client_id, payload=excluded.payload""",
                            (
                                source_namespace,
                                tenant_id,
                                agent_id,
                                client_id,
                                record_id,
                                json.dumps(record.to_dict()),
                            ),
                        )

            cur = conn.execute(
                """INSERT INTO delta_events
                   (source_namespace, tenant_id, agent_id, client_id, event_type, record_id, payload, reason, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   RETURNING seq""",
                (
                    source_namespace,
                    tenant_id,
                    agent_id,
                    client_id,
                    event_type,
                    record_id,
                    json.dumps(record.to_dict()) if record else None,
                    reason,
                    ts,
                ),
            )
            seq = int(cur.fetchone()[0])
            return DeltaEvent(
                seq=seq,
                tenant_id=tenant_id,
                agent_id=agent_id,
                client_id=client_id,
                event_type=event_type,
                record_id=record_id,
                record=record,
                reason=reason,
                created_at=ts,
            )

    def list_deltas(
        self,
        source_namespace: str,
        tenant_id: str,
        agent_id: str,
        *,
        after_seq: int = 0,
    ) -> list[DeltaEvent]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT * FROM delta_events
                   WHERE source_namespace = ? AND tenant_id = ? AND agent_id = ? AND seq > ?
                   ORDER BY seq ASC""",
                (source_namespace, tenant_id, agent_id, after_seq),
            ).fetchall()
        out: list[DeltaEvent] = []
        for r in rows:
            rec = MemoryRecord.from_dict(json.loads(r["payload"])) if r["payload"] else None
            out.append(
                DeltaEvent(
                    seq=int(r["seq"]),
                    tenant_id=r["tenant_id"],
                    agent_id=r["agent_id"],
                    client_id=r["client_id"],
                    event_type=r["event_type"],
                    record_id=r["record_id"],
                    record=rec,
                    reason=r["reason"],
                    created_at=r["created_at"],
                )
            )
        return out

    def save_checkpoint(self, checkpoint: CopyCheckpoint) -> None:
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO migration_checkpoints (migration_id, payload)
                   VALUES (?, ?)
                   ON CONFLICT(migration_id) DO UPDATE SET payload=excluded.payload""",
                (checkpoint.migration_id, json.dumps(checkpoint.to_dict())),
            )

    def load_checkpoint(self, migration_id: str) -> CopyCheckpoint | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload FROM migration_checkpoints WHERE migration_id = ?", (migration_id,)
            ).fetchone()
        if not row:
            return None
        d = json.loads(row["payload"])
        return CopyCheckpoint(
            migration_id=d["migration_id"],
            tenant_id=d["tenant_id"],
            agent_id=d["agent_id"],
            source_namespace=d["source_namespace"],
            target_namespace=d["target_namespace"],
            copied_ids=tuple(d.get("copied_ids") or ()),
            skipped_ids=tuple(d.get("skipped_ids") or ()),
            failed_ids=dict(d.get("failed_ids") or {}),
            snapshot_seq=int(d.get("snapshot_seq", 0)),
            last_delta_seq=int(d.get("last_delta_seq", 0)),
            embedding_calls_made=int(d.get("embedding_calls_made", 0)),
            status=d.get("status", "in_progress"),
            updated_at=d.get("updated_at", now_iso()),
        )

    def purge_namespace(self, namespace: str, *, purged_by: str, reason: str = "post_window_purge") -> int:
        """Delete all stored records in a retired namespace and mark it purged."""
        with self._tx() as conn:
            cur = conn.execute("DELETE FROM memory_records WHERE namespace = ?", (namespace,))
            deleted_count = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
            conn.execute(
                """INSERT INTO purged_namespaces (namespace, purged_at, purged_by, reason)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT (namespace) DO UPDATE SET purged_at = excluded.purged_at,
                       purged_by = excluded.purged_by, reason = excluded.reason""",
                (namespace, now_iso(), purged_by, reason),
            )
            return deleted_count

    def search(
        self,
        namespace: str,
        tenant_id: str,
        agent_id: str,
        client_id: str,
        query: str,
        *,
        query_embedding: Sequence[float] | None = None,
        top_k: int = 5,
        at_iso: str | None = None,
    ) -> list[MemoryRecord]:
        """Strictly scoped offline retrieval probe (token overlap + optional cosine similarity)."""
        with self._lock:
            candidates = self.list_records(
                namespace,
                tenant_id,
                agent_id,
                client_id=client_id,
                include_excluded=False,
                at_iso=at_iso,
            )
            tombstones = self.list_tombstones(namespace, tenant_id, agent_id)
        q_tokens = set(normalize_text(query).split())
        scored: list[tuple[float, str, MemoryRecord]] = []
        for rec in candidates:
            if rec.record_id in tombstones:
                continue
            r_tokens = set(normalize_text(rec.text).split())
            overlap = (len(q_tokens & r_tokens) / max(len(q_tokens), 1)) if q_tokens else 0.0
            vec_score = 0.0
            if query_embedding is not None and rec.embedding is not None:
                vec_score = max(0.0, _cosine(query_embedding, rec.embedding))
            score = max(overlap, vec_score) if query_embedding is not None else overlap
            if query_embedding is not None and rec.embedding is not None and overlap > 0:
                score = 0.5 * overlap + 0.5 * vec_score
            if score > 0:
                scored.append((score, rec.record_id, rec))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [item[2] for item in scored[:top_k]]


def _copy_record_with_provenance(
    rec: MemoryRecord,
    *,
    plan: MigrationPlan,
    embedding: tuple[float, ...] | None,
) -> MemoryRecord:
    meta = dict(rec.metadata)
    meta.update({
        "migration_id": plan.migration_id,
        "migrated_from_engine": plan.source_engine,
        "migrated_to_engine": plan.target_engine,
        "source_record_id": rec.record_id,
    })
    return MemoryRecord(
        record_id=rec.record_id,
        tenant_id=rec.tenant_id,
        agent_id=rec.agent_id,
        client_id=rec.client_id,
        text=rec.text,
        category=rec.category,
        canonical_key=rec.canonical_key,
        observation_at=rec.observation_at,
        effective_at=rec.effective_at,
        expires_at=rec.expires_at,
        confidence=rec.confidence,
        certainty=rec.certainty,
        consent_scope=rec.consent_scope,
        history=rec.history,
        source_links=rec.source_links,
        deleted=False,
        suppressed=False,
        reworded_from=rec.reworded_from,
        conflict_group=rec.conflict_group,
        embedding=embedding if embedding is not None else rec.embedding,
        metadata=meta,
        updated_at=rec.updated_at,
    )


def copy_snapshot(
    plan: MigrationPlan,
    store: EngineNamespaceStore,
    *,
    source_namespace: str,
    paid_import_approved: bool = False,
    transcript_reextraction: bool = False,
    allow_transcript_reextraction: bool = False,
    embedder: EmbedderFn | None = None,
    writer: WriterFn | None = None,
    interrupt_after: int | None = None,
    at_iso: str | None = None,
) -> CopyResult:
    """Copy one agent's eligible snapshot into an isolated target namespace with checkpoints.

    - Leaves `source_namespace` completely untouched and serving undisturbed.
    - Blocks paid operations unless `paid_import_approved=True`.
    - Blocks transcript re-extraction unless explicitly approved.
    - Resumes cleanly from any previous checkpoint without duplicating or re-embedding copied rows.
    """
    if plan.blocked:
        raise ValueError(f"Cannot copy blocked migration plan: {', '.join(plan.block_reasons)}")
    if transcript_reextraction and not (allow_transcript_reextraction and paid_import_approved):
        raise TranscriptReextractionBlockedError(
            "Full transcript re-extraction is blocked unless explicitly approved with paid_import_approved=True"
        )

    target_ns = build_target_namespace(plan.migration_id, plan.agent_id)
    if target_ns != plan.target_namespace:
        raise ValueError("Plan target_namespace mismatch")
    if source_namespace == target_ns:
        raise ValueError("Target namespace must be isolated from source namespace")

    check_iso = at_iso or now_iso()
    needs_paid_call = (embedder is not None or writer is not None or int(plan.expected_paid_operations.get("embedding_calls", 0)) > 0)
    if needs_paid_call and not paid_import_approved:
        raise PaidImportApprovalRequiredError(
            "Explicit paid_import_approved=True is required before invoking any embedder or paid writer"
        )

    existing_cp = store.load_checkpoint(plan.migration_id)
    if existing_cp is None:
        snapshot_seq = store.latest_delta_seq(source_namespace, plan.tenant_id, plan.agent_id)
        copied_set: set[str] = set()
        skipped_set: set[str] = set()
        failed_map: dict[str, str] = {}
        emb_total = 0
        last_delta_seq = snapshot_seq
    else:
        snapshot_seq = existing_cp.snapshot_seq
        copied_set = set(existing_cp.copied_ids)
        skipped_set = set(existing_cp.skipped_ids)
        failed_map = dict(existing_cp.failed_ids)
        emb_total = existing_cp.embedding_calls_made
        last_delta_seq = existing_cp.last_delta_seq

    source_tombstones = store.list_tombstones(source_namespace, plan.tenant_id, plan.agent_id)
    target_tombstones = store.list_tombstones(target_ns, plan.tenant_id, plan.agent_id)
    source_records = store.list_records(
        source_namespace,
        plan.tenant_id,
        plan.agent_id,
        include_excluded=True,
        at_iso=check_iso,
    )

    eligible_set = set(plan.eligible_record_ids)
    copied_now: list[str] = []
    skipped_already: list[str] = []
    excluded_now: list[str] = []
    emb_this_run = 0
    processed_this_run = 0

    for rec in source_records:
        if rec.record_id in copied_set:
            skipped_already.append(rec.record_id)
            continue

        if (
            rec.record_id not in eligible_set
            or rec.record_id in source_tombstones
            or rec.record_id in target_tombstones
            or rec.exclusion_reason(check_iso) is not None
        ):
            skipped_set.add(rec.record_id)
            excluded_now.append(rec.record_id)
            continue

        if interrupt_after is not None and processed_this_run >= interrupt_after:
            cp = CopyCheckpoint(
                migration_id=plan.migration_id,
                tenant_id=plan.tenant_id,
                agent_id=plan.agent_id,
                source_namespace=source_namespace,
                target_namespace=target_ns,
                copied_ids=tuple(sorted(copied_set)),
                skipped_ids=tuple(sorted(skipped_set)),
                failed_ids=dict(failed_map),
                snapshot_seq=snapshot_seq,
                last_delta_seq=last_delta_seq,
                embedding_calls_made=emb_total,
                status="interrupted",
                updated_at=now_iso(),
            )
            store.save_checkpoint(cp)
            return CopyResult(
                migration_id=plan.migration_id,
                source_namespace=source_namespace,
                target_namespace=target_ns,
                status="interrupted",
                copied_now=tuple(copied_now),
                skipped_already_copied=tuple(skipped_already),
                excluded_ids=tuple(excluded_now),
                failed=dict(failed_map),
                embedding_calls_this_run=emb_this_run,
                checkpoint=cp,
            )

        processed_this_run += 1
        try:
            vec: tuple[float, ...] | None = None
            if embedder is not None:
                emb_this_run += 1
                emb_total += 1
                vec = tuple(float(x) for x in embedder(rec))
            copied_rec = _copy_record_with_provenance(rec, plan=plan, embedding=vec)
            if writer is not None:
                writer(target_ns, copied_rec)
            inserted = store.put_record(target_ns, copied_rec, allow_resurrect=False)
            if inserted:
                copied_set.add(rec.record_id)
                copied_now.append(rec.record_id)
                failed_map.pop(rec.record_id, None)
            else:
                skipped_set.add(rec.record_id)
                excluded_now.append(rec.record_id)
        except Exception as exc:
            failed_map[rec.record_id] = f"{type(exc).__name__}: {exc}"

        # Persist checkpoint after every record so interruptions/failures resume safely.
        store.save_checkpoint(
            CopyCheckpoint(
                migration_id=plan.migration_id,
                tenant_id=plan.tenant_id,
                agent_id=plan.agent_id,
                source_namespace=source_namespace,
                target_namespace=target_ns,
                copied_ids=tuple(sorted(copied_set)),
                skipped_ids=tuple(sorted(skipped_set)),
                failed_ids=dict(failed_map),
                snapshot_seq=snapshot_seq,
                last_delta_seq=last_delta_seq,
                embedding_calls_made=emb_total,
                status="in_progress",
                updated_at=now_iso(),
            )
        )

    final_status: Literal["partial_failure", "completed"] = "partial_failure" if failed_map else "completed"
    final_cp = CopyCheckpoint(
        migration_id=plan.migration_id,
        tenant_id=plan.tenant_id,
        agent_id=plan.agent_id,
        source_namespace=source_namespace,
        target_namespace=target_ns,
        copied_ids=tuple(sorted(copied_set)),
        skipped_ids=tuple(sorted(skipped_set)),
        failed_ids=dict(failed_map),
        snapshot_seq=snapshot_seq,
        last_delta_seq=last_delta_seq,
        embedding_calls_made=emb_total,
        status=final_status,
        updated_at=now_iso(),
    )
    store.save_checkpoint(final_cp)
    return CopyResult(
        migration_id=plan.migration_id,
        source_namespace=source_namespace,
        target_namespace=target_ns,
        status=final_status,
        copied_now=tuple(copied_now),
        skipped_already_copied=tuple(skipped_already),
        excluded_ids=tuple(excluded_now),
        failed=dict(failed_map),
        embedding_calls_this_run=emb_this_run,
        checkpoint=final_cp,
    )


def reconcile_deltas(
    plan: MigrationPlan,
    store: EngineNamespaceStore,
    *,
    source_namespace: str,
    paid_import_approved: bool = False,
    embedder: EmbedderFn | None = None,
) -> DeltaReconcileResult:
    """Apply delta events (new facts, corrections, deletions, suppressions) to target namespace.

    Never resurrects a record that has a deletion tombstone in either source or target.
    """
    target_ns = plan.target_namespace
    cp = store.load_checkpoint(plan.migration_id)
    after_seq = cp.last_delta_seq if cp else 0
    deltas = store.list_deltas(source_namespace, plan.tenant_id, plan.agent_id, after_seq=after_seq)

    if deltas and embedder is not None and not paid_import_approved:
        has_write_delta = any(d.event_type in ("upsert", "correction") for d in deltas)
        if has_write_delta:
            raise PaidImportApprovalRequiredError(
                "Explicit paid_import_approved=True is required to embed delta updates"
            )

    source_tombstones = set(store.list_tombstones(source_namespace, plan.tenant_id, plan.agent_id))
    # Pre-scan deletes arriving in this batch so an earlier upsert cannot resurrect a later delete.
    batch_deletes = {d.record_id for d in deltas if d.event_type == "delete"}
    applied_seqs: list[int] = []
    upserted: list[str] = []
    corrected: list[str] = []
    deleted: list[str] = []
    suppressed: list[str] = []
    blocked_resurrection: list[str] = []
    emb_calls = 0
    last_seq = after_seq

    for event in deltas:
        target_tombstones = set(store.list_tombstones(target_ns, plan.tenant_id, plan.agent_id))
        is_tombstoned = (
            event.record_id in source_tombstones
            or event.record_id in target_tombstones
        )
        if event.event_type == "delete":
            store.delete_record(
                target_ns,
                plan.tenant_id,
                plan.agent_id,
                event.record_id,
                reason=event.reason or "delta_delete",
                deleted_at=event.created_at,
            )
            deleted.append(event.record_id)
        elif event.event_type == "suppress":
            existing = store.get_record(target_ns, plan.tenant_id, plan.agent_id, event.record_id)
            if existing is not None:
                sup_rec = MemoryRecord.from_dict({**existing.to_dict(), "suppressed": True, "updated_at": event.created_at})
                store.put_record(target_ns, sup_rec, allow_resurrect=False)
            suppressed.append(event.record_id)
        elif event.event_type in ("upsert", "correction") and event.record is not None:
            if is_tombstoned or event.record_id in batch_deletes:
                blocked_resurrection.append(event.record_id)
            else:
                vec: tuple[float, ...] | None = None
                if embedder is not None:
                    emb_calls += 1
                    vec = tuple(float(x) for x in embedder(event.record))
                existing = store.get_record(target_ns, plan.tenant_id, plan.agent_id, event.record_id)
                hist = list(event.record.history)
                if event.event_type == "correction" and existing is not None and not hist:
                    hist = list(existing.history) + [
                        {"text": existing.text, "replaced_at": event.created_at, "reason": event.reason or "correction"}
                    ]
                elif event.event_type == "correction" and existing is not None:
                    prior_texts = {h.get("text") for h in hist}
                    if existing.text not in prior_texts:
                        hist = list(existing.history) + [
                            {"text": existing.text, "replaced_at": event.created_at, "reason": event.reason or "correction"}
                        ] + [h for h in hist if h not in existing.history]
                rec_with_hist = MemoryRecord.from_dict({**event.record.to_dict(), "history": hist})
                copied = _copy_record_with_provenance(rec_with_hist, plan=plan, embedding=vec)
                inserted = store.put_record(target_ns, copied, allow_resurrect=False)
                if inserted:
                    if event.event_type == "upsert":
                        upserted.append(event.record_id)
                    else:
                        corrected.append(event.record_id)
                else:
                    blocked_resurrection.append(event.record_id)

        applied_seqs.append(event.seq)
        last_seq = max(last_seq, event.seq)

    if cp is not None:
        updated_cp = CopyCheckpoint(
            migration_id=cp.migration_id,
            tenant_id=cp.tenant_id,
            agent_id=cp.agent_id,
            source_namespace=cp.source_namespace,
            target_namespace=cp.target_namespace,
            copied_ids=tuple(sorted(set(cp.copied_ids) | set(upserted) | set(corrected))),
            skipped_ids=tuple(sorted((set(cp.skipped_ids) | set(deleted) | set(suppressed)) - set(upserted))),
            failed_ids=dict(cp.failed_ids),
            snapshot_seq=cp.snapshot_seq,
            last_delta_seq=last_seq,
            embedding_calls_made=cp.embedding_calls_made + emb_calls,
            status=cp.status,
            updated_at=now_iso(),
        )
        store.save_checkpoint(updated_cp)

    return DeltaReconcileResult(
        migration_id=plan.migration_id,
        target_namespace=target_ns,
        applied_seqs=tuple(applied_seqs),
        upserted_ids=tuple(upserted),
        corrected_ids=tuple(corrected),
        deleted_ids=tuple(deleted),
        suppressed_ids=tuple(suppressed),
        blocked_resurrection_ids=tuple(blocked_resurrection),
        embedding_calls_this_run=emb_calls,
        last_delta_seq=last_seq,
    )
