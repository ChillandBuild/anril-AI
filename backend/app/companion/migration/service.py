"""Durable, thread-safe per-agent migration report & lifecycle service (Release B).

Persists in SQLite (with `self._lock` protecting ALL reads and writes):
- Migration plans & dry-run previews (with real scoped source counts, exclusions, conflicts,
  expected paid ops, and irrecoverable differences).
- Explicit approvals (`approved_by`, `approved_at`, `paid_import_approved`).
- Copy checkpoints & idempotent `(migration_id, record_id)` guards preventing duplicate imports
  and duplicate paid embedding calls across retries / restarts.
- Verification reports (ownership, completeness, meaning, metadata, deletions, retrieval probes,
  cross-client isolation, and post-restart reload checks).
- Cutover state & fencing epochs (refuses cutover on failed or missing verification; switches ONLY
  the approved `(tenant_id, agent_id)`).
- Durable rollback reports & history (preserving post-cutover new facts, corrections, deletions,
  and suppressions; never deleting source records automatically).
"""

from __future__ import annotations

import os
import hashlib
import hmac
import uuid
from datetime import datetime, timedelta, timezone
import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Sequence

from ..agent_config import Actor, AgentConfigStore, PermissionDeniedError
from .. import release_b_pg
from ..release_b_pg import PgTarget
from ._pgstore import PgConnection
from .copier import (
    CopyResult,
    DeltaReconcileResult,
    EmbedderFn,
    EngineNamespaceStore,
    PaidImportApprovalRequiredError,
    WriterFn,
    copy_snapshot,
    reconcile_deltas,
)
from .cutover import (
    CutoverApproval,
    CutoverBlockedError,
    CutoverController,
    CutoverResult,
)
from .planner import (
    ConflictItem,
    IrrecoverableDifference,
    MemoryRecord,
    MigrationPlan,
    MigrationPlanRequest,
    now_iso,
    plan_migration,
    normalize_text,
)
from .rollback import (
    RollbackPlan,
    RollbackResult,
    execute_rollback,
    rehearse_rollback as _rehearse_rollback,
)
from .source_reader import (
    DefaultCompanionSourceBackend,
    SourceBackend,
    SourceSnapshot,
    has_record_changed,
    read_source_snapshot,
)
from .verifier import (
    MeaningComparator,
    RetrievalProbe,
    VerificationReport,
    verify_migration,
)


class MigrationNotFoundError(KeyError):
    """Raised when a migration_id cannot be found."""


def _text_hash(text: str) -> str:
    return hashlib.sha256((text or "").strip().lower().encode("utf-8")).hexdigest()


def _default_source_namespace(source_engine: str, tenant_id: str, agent_id: str) -> str:
    return f"source_{source_engine}_{tenant_id}_{agent_id}"


def _plan_from_dict(data: dict[str, Any]) -> MigrationPlan:
    return MigrationPlan(
        migration_id=data["migration_id"],
        tenant_id=data["tenant_id"],
        agent_id=data["agent_id"],
        source_engine=data["source_engine"],
        target_engine=data["target_engine"],
        target_namespace=data["target_namespace"],
        supported=bool(data["supported"]),
        blocked=bool(data["blocked"]),
        block_reasons=tuple(data.get("block_reasons") or ()),
        eligible_record_ids=tuple(data.get("eligible_record_ids") or ()),
        eligible_count=int(data.get("eligible_count", 0)),
        excluded_records=tuple(dict(r) for r in (data.get("excluded_records") or ())),
        unresolved_conflicts=tuple(
            ConflictItem(
                conflict_key=c["conflict_key"],
                record_ids=tuple(c.get("record_ids") or ()),
                reason=c["reason"],
            )
            for c in (data.get("unresolved_conflicts") or ())
        ),
        expected_paid_operations=dict(data.get("expected_paid_operations") or {}),
        irrecoverable_differences=tuple(
            IrrecoverableDifference(
                kind=d["kind"],
                detail=d["detail"],
                record_id=d.get("record_id"),
            )
            for d in (data.get("irrecoverable_differences") or ())
        ),
        retrieval_verified=bool(data.get("retrieval_verified", False)),
        retrieval_verification_note=str(data.get("retrieval_verification_note") or ""),
        config_snapshot_version=data.get("config_snapshot_version"),
        created_at=data.get("created_at") or now_iso(),
        mutated=bool(data.get("mutated", False)),
    )


def _verification_from_dict(data: dict[str, Any]) -> VerificationReport:
    return VerificationReport(
        migration_id=data["migration_id"],
        tenant_id=data["tenant_id"],
        agent_id=data["agent_id"],
        source_namespace=data["source_namespace"],
        target_namespace=data["target_namespace"],
        passed=bool(data["passed"]),
        source_count=int(data.get("source_count", 0)),
        target_count=int(data.get("target_count", 0)),
        counts_match=bool(data.get("counts_match", False)),
        meaning_checks_passed=bool(data.get("meaning_checks_passed", False)),
        missing_record_ids=tuple(data.get("missing_record_ids") or ()),
        extra_record_ids=tuple(data.get("extra_record_ids") or ()),
        meaning_mismatches=tuple(dict(m) for m in (data.get("meaning_mismatches") or ())),
        metadata_mismatches=tuple(dict(m) for m in (data.get("metadata_mismatches") or ())),
        resurrected_deleted_ids=tuple(data.get("resurrected_deleted_ids") or ()),
        duplicate_keys=tuple(data.get("duplicate_keys") or ()),
        retrieval_probe_failures=tuple(dict(f) for f in (data.get("retrieval_probe_failures") or ())),
        cross_client_leaks=tuple(dict(lk) for lk in (data.get("cross_client_leaks") or ())),
        restart_verified=bool(data.get("restart_verified", False)),
        failure_reasons=tuple(data.get("failure_reasons") or ()),
        checked_at=data.get("checked_at") or now_iso(),
    )


class MigrationApprovalError(PermissionError):
    """The approval is missing, used, expired, or was given for different parameters."""

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


class MigrationService:
    """Durable SQLite-backed service coordinating migration preview, copy, verify, cutover, and rollback."""

    def __init__(
        self,
        path: str | Path = ":memory:",
        *,
        source_backend: SourceBackend | None = None,
        namespace_store: EngineNamespaceStore | None = None,
        cutover_controller: CutoverController | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._pg: PgConnection | None = None
        self._target: PgTarget | None = None
        if isinstance(path, PgTarget):
            # Postgres: this journal, the namespaces, the cutover controller and the live-import checkpoint all
            # keep their rows in the release_b schema; no file is opened anywhere.
            self._target, self._path = path, f"postgres:{path.schema}"
            self._owns_namespace_store = namespace_store is None
            self._owns_cutover_controller = cutover_controller is None
            self._pg = PgConnection(path, "journal")
            self._conn = self._pg
            self._namespace_store = namespace_store or EngineNamespaceStore(path)
            self._cutover_controller = cutover_controller or CutoverController(path)
            self._source_backend: SourceBackend = source_backend or DefaultCompanionSourceBackend(
                namespace_store=self._namespace_store
            )
            return
        if not isinstance(path, (str, os.PathLike)):
            raise TypeError(f"MigrationService path must be a str or PathLike, got {type(path).__name__}")
        self._path = str(path)
        self._owns_namespace_store = namespace_store is None
        self._owns_cutover_controller = cutover_controller is None

        if self._path == ":memory:":
            self._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
            self._namespace_store = namespace_store or EngineNamespaceStore(":memory:")
            self._cutover_controller = cutover_controller or CutoverController(":memory:")
        else:
            release_b_pg.require_local_allowed("MigrationService")
            p = Path(self._path)
            p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(p), check_same_thread=False, isolation_level=None)
            try:
                p.chmod(0o600)
            except OSError:
                pass
            self._namespace_store = namespace_store or EngineNamespaceStore(f"{p}.namespaces.sqlite")
            self._cutover_controller = cutover_controller or CutoverController(f"{p}.cutover.sqlite")

        self._conn.row_factory = sqlite3.Row
        self._source_backend: SourceBackend = source_backend or DefaultCompanionSourceBackend(
            namespace_store=self._namespace_store
        )
        self._init_schema()

    @property
    def path(self) -> "str | PgTarget":
        """The journal's file path, or its PgTarget (derive sibling stores from `sibling_path`)."""
        return self._target if self._target is not None else self._path

    @property
    def target(self) -> "PgTarget | None":
        return self._target

    def sibling_path(self, suffix: str) -> "str | PgTarget":
        """Where a sibling store of this journal lives: ':memory:' stays in memory, a file gets
        `<journal>.<suffix>.sqlite`, and on Postgres every sibling keeps its tables in the same schema."""
        if self._target is not None:
            return self._target
        return ":memory:" if self._path == ":memory:" else f"{self._path}.{suffix}.sqlite"

    # --- the migration's own copies of people's facts: import journal + encrypted recovery snapshots ------

    @contextmanager
    def _import_journal(self):
        """The import checkpoint store, or None when no live migration ever ran here (local files only)."""
        from .live_importer import ImportCheckpointStore
        path = self.sibling_path("live_import")
        if path == ":memory:" or (isinstance(path, str) and not Path(path).exists()):
            yield None
            return
        store = ImportCheckpointStore(path)
        try:
            yield store
        finally:
            store.close()

    def _runs(self, tenant_id: str | None = None, agent_id: str | None = None) -> list[Any]:
        where = [(c, v) for c, v in (("tenant_id", tenant_id), ("agent_id", agent_id)) if v is not None]
        cond = " WHERE " + " AND ".join(f"{c} = ?" for c, _ in where) if where else ""
        with self._lock:
            return self._conn.execute("SELECT migration_id, tenant_id, agent_id, target_engine FROM migrations" + cond,
                                      tuple(v for _, v in where)).fetchall()

    def erase_copies(self, tenant_id: str, agent_id: str | None = None, user_id: str | None = None, *,
                     record_id: str | None = None, text: str | None = None) -> None:
        """Erase what a migration kept about a client, a character, a person, or one fact of theirs.

        Raises when a snapshot cannot be opened (its key is missing or changed): the caller must then say
        "not finished", never "deleted". Safe to repeat."""
        if record_id is not None and (user_id is None or agent_id is None):
            raise ValueError("One fact is erased for one person of one character")
        with self._import_journal() as journal:
            if journal is None:
                return
            runs = [str(r["migration_id"]) for r in self._runs(tenant_id, agent_id)]
            if user_id is None:
                journal.drop_snapshots(tenant_id, agent_id)
                journal.erase_texts(runs)
            elif record_id is None:
                journal.strip_snapshots(tenant_id, user_id, agent_id=agent_id)
                journal.erase_texts(runs, user_id)
            else:       # the journal's hash stays: it is what stops a catch-up from copying the fact again
                copied = {(m, str(r["source_record_id"])) for m in runs for r in journal.all_records(m)
                          if str(r["target_mem0_id"] or "") == record_id}
                words = normalize_text(text or "")
                journal.strip_snapshots(
                    tenant_id, user_id, agent_id=agent_id,
                    only=lambda mid, fact: ((mid, str(fact["record_id"])) in copied
                                            or bool(words) and normalize_text(fact["text"]) == words))

    def expire_snapshots(self, tenant_id: str, agent_id: str, cutoff: datetime) -> int:
        """Drop this character's recovery snapshots made before the client's memory limit."""
        with self._import_journal() as journal:
            return journal.drop_snapshots(tenant_id, agent_id, before=cutoff.isoformat()) if journal else 0

    def repair_copies(self, register_owner) -> int:
        """At start-up, bring copies made by an older release under the same rules: every person with a copied
        fact is registered (engine, owner), and journal rows holding the fact's words keep only a hash."""
        from app.companion.release_b_engines.contract import Owner
        with self._import_journal() as journal:
            if journal is None:
                return 0
            for run in self._runs():
                people = {str(r["client_id"]) for r in journal.all_records(str(run["migration_id"]))
                          if r["target_mem0_id"] and r["text_norm"]}      # an erased person's rows have no text
                for person in sorted(people):
                    register_owner(Owner(run["tenant_id"], run["agent_id"], person), run["target_engine"])
            return journal.scrub_plain_text()

    @property
    def namespace_store(self) -> EngineNamespaceStore:
        return self._namespace_store

    @property
    def cutover_controller(self) -> CutoverController:
        return self._cutover_controller

    @property
    def source_backend(self) -> SourceBackend:
        return self._source_backend

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                PRAGMA foreign_keys = ON;
                PRAGMA secure_delete = ON;
                -- An Anril admin's approval of ONE previewed plan: bound to its exact text (fingerprint), its
                -- engines and its paid operations, usable once, and only until it expires.
                CREATE TABLE IF NOT EXISTS migration_run_approvals (
                    approval_id TEXT PRIMARY KEY,
                    migration_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    source_engine TEXT NOT NULL,
                    target_engine TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    max_embedding_calls INTEGER NOT NULL,
                    approved_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    used_at TEXT,
                    used_by TEXT
                );
                CREATE TABLE IF NOT EXISTS migrations (
                    migration_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    source_engine TEXT NOT NULL,
                    target_engine TEXT NOT NULL,
                    source_namespace TEXT,
                    target_namespace TEXT NOT NULL,
                    status TEXT NOT NULL,
                    plan_json TEXT NOT NULL,
                    source_summary_json TEXT NOT NULL,
                    copy_summary_json TEXT,
                    cutover_json TEXT,
                    duplicate_imports_prevented INTEGER NOT NULL DEFAULT 0,
                    duplicate_paid_ops_prevented INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_migrations_scope
                    ON migrations (tenant_id, agent_id, updated_at DESC);

                CREATE TABLE IF NOT EXISTS migration_approvals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    migration_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    approval_kind TEXT NOT NULL,
                    approved_by TEXT NOT NULL,
                    actor_role TEXT NOT NULL,
                    paid_import_approved INTEGER NOT NULL,
                    notes TEXT NOT NULL,
                    approved_at TEXT NOT NULL,
                    FOREIGN KEY (migration_id) REFERENCES migrations(migration_id)
                );

                CREATE TABLE IF NOT EXISTS migration_copied_records (
                    migration_id TEXT NOT NULL,
                    record_id TEXT NOT NULL,
                    client_id TEXT NOT NULL,
                    imported INTEGER NOT NULL DEFAULT 0,
                    embedded INTEGER NOT NULL DEFAULT 0,
                    text_hash TEXT,
                    embedding_json TEXT,
                    embedding_calls INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (migration_id, record_id),
                    FOREIGN KEY (migration_id) REFERENCES migrations(migration_id)
                );

                CREATE TABLE IF NOT EXISTS migration_verifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    migration_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    passed INTEGER NOT NULL,
                    report_json TEXT NOT NULL,
                    checked_at TEXT NOT NULL,
                    FOREIGN KEY (migration_id) REFERENCES migrations(migration_id)
                );

                CREATE TABLE IF NOT EXISTS migration_rollbacks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    migration_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    report_json TEXT NOT NULL,
                    rolled_back_at TEXT NOT NULL,
                    FOREIGN KEY (migration_id) REFERENCES migrations(migration_id)
                );

                CREATE TABLE IF NOT EXISTS migration_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    migration_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    details_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (migration_id) REFERENCES migrations(migration_id)
                );
                """
            )
            # Live migration approvals also bind the retrieval probes and one cap over every paid embedding
            # (import + verification + an allowance for facts written meanwhile). Added to older files here.
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(migration_run_approvals)")}
            for name, ddl in (("probes_json", "TEXT"), ("import_calls", "INTEGER"),
                              ("verification_calls", "INTEGER NOT NULL DEFAULT 0"),
                              ("delta_allowance", "INTEGER NOT NULL DEFAULT 0")):
                if name not in cols:
                    self._conn.execute(f"ALTER TABLE migration_run_approvals ADD COLUMN {name} {ddl}")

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
            self._conn.close()     # a no-op on Postgres: the pool is shared and closed with the server
            if self._owns_namespace_store:
                self._namespace_store.close()
            if self._owns_cutover_controller:
                self._cutover_controller.close()

    def _record_event(
        self,
        conn: sqlite3.Connection,
        *,
        migration_id: str,
        tenant_id: str,
        agent_id: str,
        actor_id: str,
        event_type: str,
        details: dict[str, Any],
    ) -> None:
        conn.execute(
            """INSERT INTO migration_events
               (migration_id, tenant_id, agent_id, actor_id, event_type, details_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (migration_id, tenant_id, agent_id, actor_id, event_type, json.dumps(details), now_iso()),
        )

    def _load_migration_row(self, migration_id: str) -> sqlite3.Row:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM migrations WHERE migration_id = ?", (migration_id,)
            ).fetchone()
        if not row:
            raise MigrationNotFoundError(f"Migration {migration_id!r} not found")
        return row

    def _seed_or_sync_source_namespace(
        self,
        *,
        source_namespace: str,
        plan: MigrationPlan,
        snapshot: SourceSnapshot,
        is_initial_seed: bool,
        at_iso: str,
    ) -> dict[str, int]:
        """Populate source_namespace from snapshot or emit live delta events for changes/deletes.

        NEVER deletes source records from `source_backend`; only mirrors tombstones/deletes/
        suppressions/corrections/upserts into the namespace store delta log so reconciliation
        preserves every live change arriving during migration.
        """
        stats = {"seeded": 0, "upserts": 0, "corrections": 0, "deletes": 0, "suppressed": 0}
        if is_initial_seed:
            for tid in sorted(snapshot.tombstone_ids):
                self._namespace_store.delete_record(
                    source_namespace,
                    plan.tenant_id,
                    plan.agent_id,
                    tid,
                    reason="source_tombstone",
                    deleted_at=at_iso,
                )
            for rec in snapshot.records:
                if rec.tenant_id != plan.tenant_id or rec.agent_id != plan.agent_id:
                    continue
                if rec.deleted or rec.record_id in snapshot.tombstone_ids:
                    self._namespace_store.delete_record(
                        source_namespace,
                        plan.tenant_id,
                        plan.agent_id,
                        rec.record_id,
                        reason="source_deleted",
                        deleted_at=rec.updated_at or at_iso,
                    )
                    stats["deletes"] += 1
                else:
                    if self._namespace_store.put_record(source_namespace, rec, allow_resurrect=False):
                        stats["seeded"] += 1
            return stats

        # Subsequent sync: compare snapshot against current source_namespace and emit deltas.
        existing_records = {
            r.record_id: r
            for r in self._namespace_store.list_records(
                source_namespace, plan.tenant_id, plan.agent_id, include_excluded=True, at_iso=at_iso
            )
        }
        existing_tombs = set(
            self._namespace_store.list_tombstones(source_namespace, plan.tenant_id, plan.agent_id)
        )
        seen_ids: set[str] = set()
        for tid in sorted(snapshot.tombstone_ids - existing_tombs):
            existing = existing_records.get(tid)
            client_id = existing.client_id if existing else ""
            self._namespace_store.record_delta(
                source_namespace,
                tenant_id=plan.tenant_id,
                agent_id=plan.agent_id,
                client_id=client_id,
                event_type="delete",
                record_id=tid,
                reason="source_tombstone_delta",
                created_at=at_iso,
                apply_to_source=True,
            )
            stats["deletes"] += 1
            existing_tombs.add(tid)

        for rec in snapshot.records:
            if rec.tenant_id != plan.tenant_id or rec.agent_id != plan.agent_id:
                continue
            seen_ids.add(rec.record_id)
            if rec.deleted or rec.record_id in snapshot.tombstone_ids:
                if rec.record_id not in existing_tombs:
                    self._namespace_store.record_delta(
                        source_namespace,
                        tenant_id=plan.tenant_id,
                        agent_id=plan.agent_id,
                        client_id=rec.client_id,
                        event_type="delete",
                        record_id=rec.record_id,
                        reason="source_delete_delta",
                        created_at=rec.updated_at or at_iso,
                        apply_to_source=True,
                    )
                    stats["deletes"] += 1
                continue
            if rec.suppressed:
                prev = existing_records.get(rec.record_id)
                if prev is not None and not prev.suppressed:
                    self._namespace_store.record_delta(
                        source_namespace,
                        tenant_id=plan.tenant_id,
                        agent_id=plan.agent_id,
                        client_id=rec.client_id,
                        event_type="suppress",
                        record_id=rec.record_id,
                        reason="source_suppress_delta",
                        created_at=rec.updated_at or at_iso,
                        apply_to_source=True,
                    )
                    stats["suppressed"] += 1
                continue

            prev = existing_records.get(rec.record_id)
            if prev is None:
                if rec.record_id not in existing_tombs:
                    self._namespace_store.record_delta(
                        source_namespace,
                        tenant_id=plan.tenant_id,
                        agent_id=plan.agent_id,
                        client_id=rec.client_id,
                        event_type="upsert",
                        record_id=rec.record_id,
                        record=rec,
                        reason="source_upsert_delta",
                        created_at=rec.updated_at or at_iso,
                        apply_to_source=True,
                    )
                    stats["upserts"] += 1
            elif has_record_changed(prev, rec):
                self._namespace_store.record_delta(
                    source_namespace,
                    tenant_id=plan.tenant_id,
                    agent_id=plan.agent_id,
                    client_id=rec.client_id,
                    event_type="correction",
                    record_id=rec.record_id,
                    record=rec,
                    reason="source_correction_delta",
                    created_at=rec.updated_at or at_iso,
                    apply_to_source=True,
                )
                stats["corrections"] += 1

        return stats

    def preview(
        self,
        request: MigrationPlanRequest,
        *,
        actor: Actor,
        source_backend: SourceBackend | None = None,
        config_store: AgentConfigStore | None = None,
    ) -> MigrationPlan:
        """Read REAL scoped source memories, build a non-mutating dry-run plan, and persist the preview."""
        if not actor.can_access_tenant(request.tenant_id):
            raise PermissionDeniedError(
                f"Actor {actor.user_id!r} is not authorized to preview migrations for tenant {request.tenant_id!r}"
            )
        target_tenant = request.target_tenant_id if request.target_tenant_id is not None else request.tenant_id
        if target_tenant != request.tenant_id:
            raise PermissionDeniedError("Cross-tenant migration target is strictly forbidden")

        backend = source_backend or self._source_backend
        snapshot = read_source_snapshot(
            backend,
            request.tenant_id,
            request.agent_id,
            request.source_engine,
            actor=actor,
            at_iso=request.now_iso,
        )
        plan = plan_migration(
            request,
            snapshot.records,
            tombstone_ids=snapshot.tombstone_ids,
            config_store=config_store,
        )
        summary = snapshot.to_summary()
        summary["eligible_count"] = plan.eligible_count
        summary["excluded_count"] = len(plan.excluded_records)
        summary["conflict_count"] = len(plan.unresolved_conflicts)

        ts = now_iso()
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO migrations (
                       migration_id, tenant_id, agent_id, source_engine, target_engine,
                       source_namespace, target_namespace, status, plan_json, source_summary_json,
                       created_at, updated_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(migration_id) DO UPDATE SET
                       status = excluded.status,
                       plan_json = excluded.plan_json,
                       source_summary_json = excluded.source_summary_json,
                       updated_at = excluded.updated_at""",
                (
                    plan.migration_id,
                    plan.tenant_id,
                    plan.agent_id,
                    plan.source_engine,
                    plan.target_engine,
                    _default_source_namespace(plan.source_engine, plan.tenant_id, plan.agent_id),
                    plan.target_namespace,
                    "blocked" if plan.blocked else "previewed",
                    json.dumps(plan.to_dict()),
                    json.dumps(summary),
                    ts,
                    ts,
                ),
            )
            self._record_event(
                conn,
                migration_id=plan.migration_id,
                tenant_id=plan.tenant_id,
                agent_id=plan.agent_id,
                actor_id=actor.user_id,
                event_type="migration.previewed",
                details={
                    "source_engine": plan.source_engine,
                    "target_engine": plan.target_engine,
                    "eligible_count": plan.eligible_count,
                    "excluded_count": len(plan.excluded_records),
                    "conflict_count": len(plan.unresolved_conflicts),
                    "blocked": plan.blocked,
                },
            )
        return plan

    def _get_copied_record_state(self, migration_id: str, record_id: str) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(
                """SELECT * FROM migration_copied_records
                   WHERE migration_id = ? AND record_id = ?""",
                (migration_id, record_id),
            ).fetchone()

    def _mark_embedded_record(
        self,
        migration_id: str,
        record_id: str,
        client_id: str,
        text_hash: str,
        embedding: Sequence[float],
    ) -> None:
        ts = now_iso()
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO migration_copied_records
                   (migration_id, record_id, client_id, imported, embedded, text_hash, embedding_json, embedding_calls, updated_at)
                   VALUES (?, ?, ?, 0, 1, ?, ?, 1, ?)
                   ON CONFLICT(migration_id, record_id) DO UPDATE SET
                       embedded = 1,
                       text_hash = excluded.text_hash,
                       embedding_json = excluded.embedding_json,
                       embedding_calls = migration_copied_records.embedding_calls + 1,
                       updated_at = excluded.updated_at""",
                (migration_id, record_id, client_id, text_hash, json.dumps(list(embedding)), ts),
            )

    def _mark_imported_record(self, migration_id: str, record_id: str, client_id: str) -> None:
        ts = now_iso()
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO migration_copied_records
                   (migration_id, record_id, client_id, imported, embedded, embedding_json, embedding_calls, updated_at)
                   VALUES (?, ?, ?, 1, 0, NULL, 0, ?)
                   ON CONFLICT(migration_id, record_id) DO UPDATE SET
                       imported = 1,
                       updated_at = excluded.updated_at""",
                (migration_id, record_id, client_id, ts),
            )

    def approve_and_copy(
        self,
        migration_id: str,
        *,
        actor: Actor,
        paid_import_approved: bool = False,
        source_namespace: str | None = None,
        notes: str = "",
        embedder: EmbedderFn | None = None,
        writer: WriterFn | None = None,
        interrupt_after: int | None = None,
        source_backend: SourceBackend | None = None,
        refresh_source: bool = False,
        reconcile_live_deltas: bool = True,
        at_iso: str | None = None,
    ) -> CopyResult:
        """Persist explicit approval and copy/resume an agent's snapshot with duplicate prevention."""
        row = self._load_migration_row(migration_id)
        plan = _plan_from_dict(json.loads(row["plan_json"]))

        if not actor.can_edit_agent(plan.tenant_id):
            raise PermissionDeniedError("Actor is not authorized to execute migration copy for this tenant")
        if plan.blocked:
            raise ValueError(f"Cannot copy blocked migration plan: {', '.join(plan.block_reasons)}")

        needs_paid = (
            embedder is not None
            or writer is not None
            or int(plan.expected_paid_operations.get("embedding_calls", 0)) > 0
        )
        if needs_paid and not paid_import_approved:
            raise PaidImportApprovalRequiredError(
                "Explicit paid_import_approved=True is required before invoking any embedder or paid writer"
            )

        check_iso = at_iso or now_iso()
        src_ns = source_namespace or row["source_namespace"] or _default_source_namespace(
            plan.source_engine, plan.tenant_id, plan.agent_id
        )

        # Persist explicit approval before starting copy work.
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO migration_approvals
                   (migration_id, tenant_id, agent_id, approval_kind, approved_by, actor_role,
                    paid_import_approved, notes, approved_at)
                   VALUES (?, ?, ?, 'copy', ?, ?, ?, ?, ?)""",
                (
                    migration_id,
                    plan.tenant_id,
                    plan.agent_id,
                    actor.user_id,
                    actor.role,
                    1 if paid_import_approved else 0,
                    notes,
                    check_iso,
                ),
            )
            conn.execute(
                "UPDATE migrations SET source_namespace = ?, updated_at = ? WHERE migration_id = ?",
                (src_ns, check_iso, migration_id),
            )

        # Ensure source_namespace is seeded (never deleted) and capture live deltas on refresh/resume.
        existing_cp = self._namespace_store.load_checkpoint(migration_id)
        backend = source_backend or self._source_backend
        if existing_cp is None or refresh_source:
            snapshot = read_source_snapshot(
                backend,
                plan.tenant_id,
                plan.agent_id,
                plan.source_engine,
                actor=actor,
                at_iso=check_iso,
            )
            self._seed_or_sync_source_namespace(
                source_namespace=src_ns,
                plan=plan,
                snapshot=snapshot,
                is_initial_seed=(existing_cp is None),
                at_iso=check_iso,
            )

        # Register agent in cutover controller pointing at source_namespace (no-op if already registered).
        self._cutover_controller.register_agent(
            tenant_id=plan.tenant_id,
            agent_id=plan.agent_id,
            engine=plan.source_engine,
            namespace=src_ns,
        )

        dup_imports_prevented = 0
        dup_paid_prevented = 0
        real_embedder_calls = 0
        guard_lock = threading.Lock()

        def _guarded_embedder(rec: MemoryRecord) -> Sequence[float]:
            nonlocal dup_paid_prevented, real_embedder_calls
            assert embedder is not None
            t_hash = _text_hash(rec.text)
            state = self._get_copied_record_state(migration_id, rec.record_id)
            if (
                state is not None
                and state["embedded"]
                and state["embedding_json"]
                and state["text_hash"] == t_hash
            ):
                with guard_lock:
                    dup_paid_prevented += 1
                return tuple(float(x) for x in json.loads(state["embedding_json"]))
            with guard_lock:
                real_embedder_calls += 1
            vec = tuple(float(x) for x in embedder(rec))
            self._mark_embedded_record(migration_id, rec.record_id, rec.client_id, t_hash, vec)
            return vec

        def _guarded_writer(target_ns: str, rec: MemoryRecord) -> None:
            nonlocal dup_imports_prevented
            assert writer is not None
            state = self._get_copied_record_state(migration_id, rec.record_id)
            if state is not None and state["imported"]:
                with guard_lock:
                    dup_imports_prevented += 1
                return
            writer(target_ns, rec)
            self._mark_imported_record(migration_id, rec.record_id, rec.client_id)

        copy_res = copy_snapshot(
            plan,
            self._namespace_store,
            source_namespace=src_ns,
            paid_import_approved=paid_import_approved,
            embedder=_guarded_embedder if embedder is not None else None,
            writer=_guarded_writer if writer is not None else None,
            interrupt_after=interrupt_after,
            at_iso=check_iso,
        )

        # Ensure copied_now records are recorded as imported even when no custom writer callback was supplied.
        for rid in copy_res.copied_now:
            rec = self._namespace_store.get_record(plan.target_namespace, plan.tenant_id, plan.agent_id, rid)
            client_id = rec.client_id if rec else ""
            self._mark_imported_record(migration_id, rid, client_id)

        delta_res: DeltaReconcileResult | None = None
        if reconcile_live_deltas and copy_res.status == "completed":
            delta_res = reconcile_deltas(
                plan,
                self._namespace_store,
                source_namespace=src_ns,
                paid_import_approved=paid_import_approved,
                embedder=_guarded_embedder if embedder is not None else None,
            )

        status_map = {
            "completed": "copied",
            "interrupted": "interrupted",
            "partial_failure": "partial_failure",
            "in_progress": "in_progress",
        }
        new_status = status_map.get(copy_res.status, copy_res.status)
        final_cp = self._namespace_store.load_checkpoint(migration_id) or copy_res.checkpoint
        copy_summary = {
            "status": copy_res.status,
            "source_namespace": copy_res.source_namespace,
            "target_namespace": copy_res.target_namespace,
            "copied_count": len(final_cp.copied_ids),
            "copied_ids": list(final_cp.copied_ids),
            "skipped_ids": list(final_cp.skipped_ids),
            "excluded_ids": list(copy_res.excluded_ids),
            "failed": dict(final_cp.failed_ids),
            "embedding_calls_this_run": real_embedder_calls,
            "embedding_calls_made": final_cp.embedding_calls_made,
            "snapshot_seq": final_cp.snapshot_seq,
            "last_delta_seq": final_cp.last_delta_seq,
            "deltas_applied": list(delta_res.applied_seqs) if delta_res else [],
        }

        ts = now_iso()
        with self._tx() as conn:
            conn.execute(
                """UPDATE migrations
                   SET status = ?,
                       copy_summary_json = ?,
                       duplicate_imports_prevented = duplicate_imports_prevented + ?,
                       duplicate_paid_ops_prevented = duplicate_paid_ops_prevented + ?,
                       updated_at = ?
                   WHERE migration_id = ?""",
                (
                    new_status,
                    json.dumps(copy_summary),
                    dup_imports_prevented,
                    dup_paid_prevented,
                    ts,
                    migration_id,
                ),
            )
            self._record_event(
                conn,
                migration_id=migration_id,
                tenant_id=plan.tenant_id,
                agent_id=plan.agent_id,
                actor_id=actor.user_id,
                event_type=f"migration.copy_{copy_res.status}",
                details={
                    "copied_now": len(copy_res.copied_now),
                    "skipped_already_copied": len(copy_res.skipped_already_copied),
                    "failed_count": len(copy_res.failed),
                    "embedding_calls_this_run": copy_res.embedding_calls_this_run,
                    "duplicate_imports_prevented": dup_imports_prevented,
                    "duplicate_paid_ops_prevented": dup_paid_prevented,
                },
            )

        return copy_res

    def reconcile_source_deltas(
        self,
        migration_id: str,
        *,
        actor: Actor,
        source_backend: SourceBackend | None = None,
        paid_import_approved: bool = False,
        embedder: EmbedderFn | None = None,
        at_iso: str | None = None,
    ) -> DeltaReconcileResult:
        """Pull live source changes/deletions/suppressions into target namespace without resurrecting deletes."""
        row = self._load_migration_row(migration_id)
        plan = _plan_from_dict(json.loads(row["plan_json"]))
        if not actor.can_edit_agent(plan.tenant_id):
            raise PermissionDeniedError("Actor is not authorized to reconcile deltas for this tenant")
        check_iso = at_iso or now_iso()
        src_ns = row["source_namespace"] or _default_source_namespace(plan.source_engine, plan.tenant_id, plan.agent_id)
        backend = source_backend or self._source_backend
        snapshot = read_source_snapshot(
            backend,
            plan.tenant_id,
            plan.agent_id,
            plan.source_engine,
            actor=actor,
            at_iso=check_iso,
        )
        self._seed_or_sync_source_namespace(
            source_namespace=src_ns,
            plan=plan,
            snapshot=snapshot,
            is_initial_seed=False,
            at_iso=check_iso,
        )
        return reconcile_deltas(
            plan,
            self._namespace_store,
            source_namespace=src_ns,
            paid_import_approved=paid_import_approved,
            embedder=embedder,
        )

    def verify(
        self,
        migration_id: str,
        *,
        actor: Actor,
        probes: Sequence[RetrievalProbe],
        meaning_comparator: MeaningComparator | None = None,
        expected_records_override: Sequence[MemoryRecord] | None = None,
        deleted_ids_override: set[str] | frozenset[str] | None = None,
        require_retrieval_probes: bool = True,
        require_restart_check: bool = True,
        store_reloader: Callable[[], EngineNamespaceStore] | None = None,
        at_iso: str | None = None,
    ) -> VerificationReport:
        """Run independent verification and persist the report durably."""
        row = self._load_migration_row(migration_id)
        plan = _plan_from_dict(json.loads(row["plan_json"]))
        if not actor.can_edit_agent(plan.tenant_id):
            raise PermissionDeniedError("Actor is not authorized to verify this migration")

        src_ns = row["source_namespace"] or _default_source_namespace(plan.source_engine, plan.tenant_id, plan.agent_id)
        report = verify_migration(
            migration_id=migration_id,
            tenant_id=plan.tenant_id,
            agent_id=plan.agent_id,
            source_namespace=src_ns,
            target_namespace=plan.target_namespace,
            store=self._namespace_store,
            probes=probes,
            meaning_comparator=meaning_comparator,
            expected_records_override=expected_records_override,
            deleted_ids_override=deleted_ids_override,
            require_retrieval_probes=require_retrieval_probes,
            require_restart_check=require_restart_check,
            store_reloader=store_reloader,
            at_iso=at_iso,
        )

        new_status = "verified" if report.passed else "verification_failed"
        ts = now_iso()
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO migration_verifications
                   (migration_id, tenant_id, agent_id, passed, report_json, checked_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    migration_id,
                    plan.tenant_id,
                    plan.agent_id,
                    1 if report.passed else 0,
                    json.dumps(report.to_dict()),
                    report.checked_at,
                ),
            )
            conn.execute(
                "UPDATE migrations SET status = ?, updated_at = ? WHERE migration_id = ?",
                (new_status, ts, migration_id),
            )
            self._record_event(
                conn,
                migration_id=migration_id,
                tenant_id=plan.tenant_id,
                agent_id=plan.agent_id,
                actor_id=actor.user_id,
                event_type="migration.verified" if report.passed else "migration.verification_failed",
                details={
                    "passed": report.passed,
                    "failure_reasons": list(report.failure_reasons),
                    "source_count": report.source_count,
                    "target_count": report.target_count,
                    "restart_verified": report.restart_verified,
                },
            )
        return report

    def cutover(
        self,
        migration_id: str,
        *,
        actor: Actor,
        approved: bool = True,
        approval_notes: str = "",
        rollback_window_hours: int = 168,
        expected_epoch: int | None = None,
        config_store: AgentConfigStore | None = None,
        cutover_at: str | None = None,
    ) -> CutoverResult:
        """Atomically cut over ONLY the approved `(tenant_id, agent_id)` if verification passed."""
        row = self._load_migration_row(migration_id)
        plan = _plan_from_dict(json.loads(row["plan_json"]))
        if not actor.can_edit_agent(plan.tenant_id):
            raise PermissionDeniedError("Actor is not authorized to cut over this agent")

        with self._lock:
            ver_row = self._conn.execute(
                """SELECT report_json FROM migration_verifications
                   WHERE migration_id = ? ORDER BY id DESC LIMIT 1""",
                (migration_id,),
            ).fetchone()
        if ver_row is None:
            with self._tx() as conn:
                self._record_event(
                    conn,
                    migration_id=migration_id,
                    tenant_id=plan.tenant_id,
                    agent_id=plan.agent_id,
                    actor_id=actor.user_id,
                    event_type="migration.cutover_blocked",
                    details={"reason": "missing_verification_report"},
                )
            raise CutoverBlockedError("Verification report is required before cutover")

        report = _verification_from_dict(json.loads(ver_row["report_json"]))
        approval = CutoverApproval(
            migration_id=migration_id,
            tenant_id=plan.tenant_id,
            agent_id=plan.agent_id,
            approved=approved,
            approved_by=actor.user_id,
            actor_role=actor.role,
            approved_at=cutover_at or now_iso(),
            notes=approval_notes,
        )

        # Ensure source namespace is registered before cutover.
        src_ns = row["source_namespace"] or _default_source_namespace(plan.source_engine, plan.tenant_id, plan.agent_id)
        self._cutover_controller.register_agent(
            tenant_id=plan.tenant_id,
            agent_id=plan.agent_id,
            engine=plan.source_engine,
            namespace=src_ns,
        )

        result = self._cutover_controller.execute_cutover(
            tenant_id=plan.tenant_id,
            agent_id=plan.agent_id,
            target_engine=plan.target_engine,
            report=report,
            approval=approval,
            actor=actor,
            rollback_window_hours=rollback_window_hours,
            expected_epoch=expected_epoch,
            config_store=config_store,
            cutover_at=cutover_at,
        )

        cutover_payload = {
            "applied": result.applied,
            "previous_engine": result.previous_engine,
            "previous_namespace": result.previous_namespace,
            "active_engine": result.active_engine,
            "active_namespace": result.active_namespace,
            "fencing_epoch": result.fencing_epoch,
            "rollback_until": result.rollback_until,
            "approved_by": approval.approved_by,
            "approved_at": approval.approved_at,
            "routing_state": result.routing_state.to_dict(),
        }
        ts = now_iso()
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO migration_approvals
                   (migration_id, tenant_id, agent_id, approval_kind, approved_by, actor_role,
                    paid_import_approved, notes, approved_at)
                   VALUES (?, ?, ?, 'cutover', ?, ?, 0, ?, ?)""",
                (
                    migration_id,
                    plan.tenant_id,
                    plan.agent_id,
                    actor.user_id,
                    actor.role,
                    approval_notes,
                    approval.approved_at,
                ),
            )
            conn.execute(
                """UPDATE migrations
                   SET status = 'cutover_completed', cutover_json = ?, updated_at = ?
                   WHERE migration_id = ?""",
                (json.dumps(cutover_payload), ts, migration_id),
            )
            self._record_event(
                conn,
                migration_id=migration_id,
                tenant_id=plan.tenant_id,
                agent_id=plan.agent_id,
                actor_id=actor.user_id,
                event_type="migration.cutover_completed",
                details={
                    "previous_engine": result.previous_engine,
                    "active_engine": result.active_engine,
                    "fencing_epoch": result.fencing_epoch,
                    "rollback_until": result.rollback_until,
                },
            )
        return result

    def rehearse_rollback(
        self,
        migration_id: str,
        *,
        actor: Actor,
        now: str | None = None,
    ) -> RollbackPlan:
        """Non-mutating rehearsal of rollback for an approved migration."""
        row = self._load_migration_row(migration_id)
        if not actor.can_access_tenant(row["tenant_id"]):
            raise PermissionDeniedError("Actor is not authorized to rehearse rollback for this tenant")
        return _rehearse_rollback(
            tenant_id=row["tenant_id"],
            agent_id=row["agent_id"],
            store=self._namespace_store,
            controller=self._cutover_controller,
            now=now,
        )

    def rollback(
        self,
        migration_id: str,
        *,
        actor: Actor,
        approved: bool = False,
        config_store: AgentConfigStore | None = None,
        now: str | None = None,
    ) -> RollbackResult:
        """Execute rollback and persist a durable rollback report preserving post-cutover changes."""
        row = self._load_migration_row(migration_id)
        plan = _plan_from_dict(json.loads(row["plan_json"]))
        if not actor.can_edit_agent(plan.tenant_id):
            raise PermissionDeniedError("Actor is not authorized to roll back this agent")

        result = execute_rollback(
            tenant_id=plan.tenant_id,
            agent_id=plan.agent_id,
            store=self._namespace_store,
            controller=self._cutover_controller,
            actor=actor,
            approved=approved,
            config_store=config_store,
            now=now,
        )

        rb_at = now or now_iso()
        rb_payload = {
            "migration_id": migration_id,
            "tenant_id": result.tenant_id,
            "agent_id": result.agent_id,
            "rolled_back": result.rolled_back,
            "from_engine": result.from_engine,
            "from_namespace": result.from_namespace,
            "active_engine": result.active_engine,
            "active_namespace": result.active_namespace,
            "fencing_epoch": result.fencing_epoch,
            "preserved_new_fact_ids": list(result.preserved_new_fact_ids),
            "preserved_correction_ids": list(result.preserved_correction_ids),
            "preserved_erasure_ids": list(result.preserved_erasure_ids),
            "preserved_suppressed_ids": list(result.preserved_suppressed_ids),
            "resurrection_blocked_ids": list(result.resurrection_blocked_ids),
            "routing_state": result.routing_state.to_dict(),
            "actor_id": actor.user_id,
            "rolled_back_at": rb_at,
        }
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO migration_rollbacks
                   (migration_id, tenant_id, agent_id, actor_id, report_json, rolled_back_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    migration_id,
                    plan.tenant_id,
                    plan.agent_id,
                    actor.user_id,
                    json.dumps(rb_payload),
                    rb_at,
                ),
            )
            conn.execute(
                "UPDATE migrations SET status = 'rolled_back', updated_at = ? WHERE migration_id = ?",
                (rb_at, migration_id),
            )
            self._record_event(
                conn,
                migration_id=migration_id,
                tenant_id=plan.tenant_id,
                agent_id=plan.agent_id,
                actor_id=actor.user_id,
                event_type="migration.rolled_back",
                details={
                    "from_engine": result.from_engine,
                    "active_engine": result.active_engine,
                    "fencing_epoch": result.fencing_epoch,
                    "preserved_new_fact_ids": list(result.preserved_new_fact_ids),
                    "preserved_correction_ids": list(result.preserved_correction_ids),
                    "preserved_erasure_ids": list(result.preserved_erasure_ids),
                    "preserved_suppressed_ids": list(result.preserved_suppressed_ids),
                    "resurrection_blocked_ids": list(result.resurrection_blocked_ids),
                },
            )
        return result

    # --- server-side approval, bound to the exact previewed plan -----------------------------------

    def plan_fingerprint(self, migration_id: str) -> str:
        """sha256 of the stored plan text: any change to the plan (records, engines, cost) changes it."""
        row = self._load_migration_row(migration_id)
        canonical = json.dumps(json.loads(row["plan_json"]), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def issue_approval(self, migration_id: str, *, actor: Actor, expected_fingerprint: str,
                       ttl_seconds: int = 900, now: datetime | None = None, probes_json: str | None = None,
                       import_calls: int | None = None, verification_calls: int = 0,
                       delta_allowance: int = 0) -> dict[str, Any]:
        if not actor.is_admin():
            raise PermissionDeniedError("Only an Anril admin may approve a migration")
        row = self._load_migration_row(migration_id)
        plan = _plan_from_dict(json.loads(row["plan_json"]))
        if plan.blocked:
            raise MigrationApprovalError("A blocked plan cannot be approved", reason="plan_blocked")
        fingerprint = self.plan_fingerprint(migration_id)
        if not hmac.compare_digest(fingerprint, expected_fingerprint):
            raise MigrationApprovalError("The plan changed since it was shown", reason="plan_changed")
        at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        approval = {
            "approval_id": f"mapr_{uuid.uuid4().hex}", "migration_id": migration_id,
            "tenant_id": plan.tenant_id, "agent_id": plan.agent_id, "source_engine": plan.source_engine,
            "target_engine": plan.target_engine, "fingerprint": fingerprint,
            "max_embedding_calls": int(plan.expected_paid_operations.get("embedding_calls", 0)),
            "probes_json": probes_json, "import_calls": import_calls,
            "verification_calls": max(0, int(verification_calls)), "delta_allowance": max(0, int(delta_allowance)),
            "approved_by": actor.user_id, "created_at": at.isoformat(),
            "expires_at": (at + timedelta(seconds=max(60, min(int(ttl_seconds), 86_400)))).isoformat(),
        }
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO migration_run_approvals (approval_id, migration_id, tenant_id, agent_id, source_engine, "
                "target_engine, fingerprint, max_embedding_calls, approved_by, created_at, expires_at, probes_json, "
                "import_calls, verification_calls, delta_allowance) "
                "VALUES (:approval_id, :migration_id, :tenant_id, :agent_id, :source_engine, :target_engine, "
                ":fingerprint, :max_embedding_calls, :approved_by, :created_at, :expires_at, :probes_json, "
                ":import_calls, :verification_calls, :delta_allowance)", approval)
            self._record_event(conn, migration_id=migration_id, tenant_id=plan.tenant_id, agent_id=plan.agent_id,
                               actor_id=actor.user_id, event_type="migration.approved",
                               details={"approval_id": approval["approval_id"], "fingerprint": fingerprint})
        return approval

    def _consume_approval(self, approval_id: str, *, migration_id: str, tenant_id: str, agent_id: str,
                          actor: Actor, now: datetime) -> sqlite3.Row:
        fingerprint = self.plan_fingerprint(migration_id)
        plan = _plan_from_dict(json.loads(self._load_migration_row(migration_id)["plan_json"]))
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM migration_run_approvals WHERE approval_id = ?", (approval_id,)).fetchone()
            checks = (
                (row is not None, "approval_missing"),
                (row is not None and row["used_at"] is None, "approval_used"),
                (row is not None and (row["migration_id"], row["tenant_id"], row["agent_id"])
                 == (migration_id, tenant_id, agent_id), "approval_scope_mismatch"),
                (row is not None and (row["source_engine"], row["target_engine"])
                 == (plan.source_engine, plan.target_engine), "approval_engine_mismatch"),
                (row is not None and hmac.compare_digest(row["fingerprint"], fingerprint), "plan_changed"),
                (row is not None and datetime.fromisoformat(row["expires_at"]) > now, "approval_expired"),
            )
            for ok, reason in checks:
                if not ok:
                    raise MigrationApprovalError(f"Migration approval refused: {reason}", reason=reason)
            used = conn.execute("UPDATE migration_run_approvals SET used_at = ?, used_by = ? "
                                "WHERE approval_id = ? AND used_at IS NULL",
                                (now.isoformat(), actor.user_id, approval_id))
            if used.rowcount != 1:
                raise MigrationApprovalError("Migration approval refused: approval_used", reason="approval_used")
        return row

    def execute_approved(self, migration_id: str, *, approval_id: str, actor: Actor, tenant_id: str,
                         agent_id: str, embedder: EmbedderFn | None, probes: Sequence[RetrievalProbe],
                         config_store: AgentConfigStore | None = None, now: datetime | None = None) -> dict:
        """Copy, verify and cut over, only under a fresh admin approval for exactly this plan.

        The approval is used up first, so a second request with the same approval does nothing. The
        embedder is capped at the number of paid calls the approved plan showed.
        """
        if config_store is not None:
            # Switching a live agent's chat goes only through migration.live_flow.LiveMigrationRunner
            # (prepare -> approve -> execute routes): it reads the live Card V1, stages settings, catches
            # up, proves the switch and can roll back with write-back. This method copies into an
            # isolated store and must never move a real agent.
            raise MigrationApprovalError("Use the live migration runner to switch a live agent",
                                         reason="use_live_migration_runner")

        if not actor.is_admin():
            raise PermissionDeniedError("Only an Anril admin may run a migration")
        at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        approval = self._consume_approval(approval_id, migration_id=migration_id, tenant_id=tenant_id,
                                          agent_id=agent_id, actor=actor, now=at)
        cap, used = int(approval["max_embedding_calls"]), 0

        def capped(rec):
            nonlocal used
            used += 1
            if used > cap:
                raise MigrationApprovalError("More paid calls than were approved", reason="paid_calls_over_approval")
            return embedder(rec)

        copy = self.approve_and_copy(migration_id, actor=actor, paid_import_approved=cap > 0,
                                     embedder=capped if embedder is not None else None,
                                     notes=f"approval:{approval_id}", at_iso=at.isoformat())
        report = self.verify(migration_id, actor=actor, probes=probes, at_iso=at.isoformat())
        if not report.passed:
            return {"status": "verification_failed", "approval_id": approval_id,
                    "failure_reasons": list(report.failure_reasons), "copied": len(copy.copied_now)}
        cut = self.cutover(migration_id, actor=actor, approved=True, approval_notes=f"approval:{approval_id}",
                           config_store=config_store, cutover_at=at.isoformat())
        return {"status": "cut_over", "approval_id": approval_id, "active_engine": cut.active_engine,
                "fencing_epoch": cut.fencing_epoch, "rollback_until": cut.rollback_until,
                "copied": len(copy.copied_now), "paid_calls": used}

    def execute_approved_live(
        self,
        migration_id: str,
        *,
        approval_id: str,
        actor: Actor,
        tenant_id: str,
        agent_id: str,
        target_engine: Any,
        calls_factory: Callable[[Any], Any],
        probes: Sequence[RetrievalProbe],
        config_store: AgentConfigStore | None = None,
        snapshot_path: str | Path | None = None,
        snapshot_key: str | bytes | None = None,
        delta_events: Sequence[Any] = (),
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Run a real non-inference import into a live `Mem0ReleaseBEngine`, verify, and cut over.

        Enforces the same single-use admin approval and paid-embedding call cap as `execute_approved`.
        If verification fails, routing is left completely untouched on the legacy engine.
        """
        from .live_importer import LiveMem0Importer

        if not actor.is_admin():
            raise PermissionDeniedError("Only an Anril admin may run a migration")
        if config_store is not None:
            # Switching a live agent's chat goes only through migration.live_flow.LiveMigrationRunner
            # (prepare -> approve -> execute routes): it reads the live Card V1, stages settings, catches
            # up, proves the switch and can roll back with write-back. This method copies into an
            # isolated store and must never move a real agent.
            raise MigrationApprovalError("Use the live migration runner to switch a live agent",
                                         reason="use_live_migration_runner")
        if not callable(getattr(target_engine, "import_records", None)):
            raise MigrationApprovalError(
                "Target engine does not support live non-inference import",
                reason="migration_import_not_available",
            )
        at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        approval = self._consume_approval(
            approval_id,
            migration_id=migration_id,
            tenant_id=tenant_id,
            agent_id=agent_id,
            actor=actor,
            now=at,
        )
        row = self._load_migration_row(migration_id)
        plan = _plan_from_dict(json.loads(row["plan_json"]))
        cap = int(approval["max_embedding_calls"])
        used = 0
        cap_lock = threading.Lock()

        class _CappedCalls:
            def __init__(self, inner: Any) -> None:
                self._inner = inner

            def embed(self, text: str, *, kind: str, idempotency_key: str) -> Any:
                nonlocal used
                with cap_lock:
                    if used + 1 > cap:
                        raise MigrationApprovalError(
                            "More paid calls than were approved",
                            reason="paid_calls_over_approval",
                        )
                    used += 1
                return self._inner.embed(text, kind=kind, idempotency_key=idempotency_key)

            def write(self, *args: Any, **kwargs: Any) -> Any:
                raise RuntimeError("Direct non-inference migration forbids LLM writer calls")

        def capped_factory(owner: Any) -> _CappedCalls:
            return _CappedCalls(calls_factory(owner))

        snapshot = read_source_snapshot(
            self._source_backend,
            plan.tenant_id,
            plan.agent_id,
            plan.source_engine,
            actor=actor,
            at_iso=at.isoformat(),
        )
        src_ns = row["source_namespace"] or _default_source_namespace(
            plan.source_engine, plan.tenant_id, plan.agent_id
        )
        self._cutover_controller.register_agent(
            tenant_id=plan.tenant_id,
            agent_id=plan.agent_id,
            engine=plan.source_engine,
            namespace=src_ns,
        )

        cp_path = self.sibling_path("live_import")
        importer = LiveMem0Importer(
            target_engine,
            checkpoint_path=cp_path,
            cutover_controller=self._cutover_controller,
        )
        try:
            imp_res = importer.run_import(
                snapshot,
                migration_id=migration_id,
                calls_factory=capped_factory,
                snapshot_path=snapshot_path,
                snapshot_key=snapshot_key,
                delta_events=delta_events,
                at_iso=at.isoformat(),
            )
            if imp_res.status != "completed":
                with self._tx() as conn:
                    conn.execute(
                        "UPDATE migrations SET status = ?, copy_summary_json = ?, updated_at = ? WHERE migration_id = ?",
                        (imp_res.status, json.dumps(imp_res.to_dict()), now_iso(), migration_id),
                    )
                    self._record_event(
                        conn,
                        migration_id=migration_id,
                        tenant_id=plan.tenant_id,
                        agent_id=plan.agent_id,
                        actor_id=actor.user_id,
                        event_type=f"migration.live_import_{imp_res.status}",
                        details=imp_res.to_dict(),
                    )
                return {
                    "status": imp_res.status,
                    "approval_id": approval_id,
                    "failed": imp_res.failed,
                    "copied": len(imp_res.imported_now),
                    "paid_calls": used,
                    "llm_calls": imp_res.llm_calls,
                }

            # Verification reads may also embed query vectors; keep them outside the import cap
            # via the raw calls_factory so probe checks don't falsely hit import's record cap.
            ver_report = importer.verify_live_target(
                snapshot,
                migration_id=migration_id,
                probes=probes,
                calls_factory=calls_factory,
                at_iso=at.isoformat(),
            )
            with self._tx() as conn:
                conn.execute(
                    """INSERT INTO migration_verifications
                       (migration_id, tenant_id, agent_id, passed, report_json, checked_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        migration_id,
                        plan.tenant_id,
                        plan.agent_id,
                        1 if ver_report.passed else 0,
                        json.dumps(ver_report.to_dict()),
                        ver_report.checked_at,
                    ),
                )
                conn.execute(
                    "UPDATE migrations SET status = ?, copy_summary_json = ?, updated_at = ? WHERE migration_id = ?",
                    (
                        "verified" if ver_report.passed else "verification_failed",
                        json.dumps(imp_res.to_dict()),
                        now_iso(),
                        migration_id,
                    ),
                )
            if not ver_report.passed:
                return {
                    "status": "verification_failed",
                    "approval_id": approval_id,
                    "failure_reasons": list(ver_report.failure_reasons),
                    "copied": len(imp_res.imported_now),
                    "paid_calls": used,
                    "llm_calls": imp_res.llm_calls,
                }

            cut = importer.cutover_after_verify(
                verification=ver_report,
                actor=actor,
                target_engine_id=plan.target_engine,
                source_namespace=src_ns,
                approval_notes=f"approval:{approval_id}",
                config_store=config_store,
                cutover_at=at.isoformat(),
            )
            with self._tx() as conn:
                conn.execute(
                    "UPDATE migrations SET status = 'cutover_completed', cutover_json = ?, updated_at = ? WHERE migration_id = ?",
                    (
                        json.dumps({
                            "applied": cut.applied,
                            "previous_engine": cut.previous_engine,
                            "active_engine": cut.active_engine,
                            "fencing_epoch": cut.fencing_epoch,
                            "rollback_until": cut.rollback_until,
                            "approved_by": actor.user_id,
                            "approved_at": at.isoformat(),
                            "routing_state": cut.routing_state.to_dict(),
                        }),
                        now_iso(),
                        migration_id,
                    ),
                )
            return {
                "status": "cut_over",
                "approval_id": approval_id,
                "active_engine": cut.active_engine,
                "fencing_epoch": cut.fencing_epoch,
                "rollback_until": cut.rollback_until,
                "copied": len(imp_res.imported_now),
                "paid_calls": used,
                "llm_calls": imp_res.llm_calls,
            }
        finally:
            importer.close()

    def get_report(
        self,
        tenant_id: str,
        agent_id: str,
        *,
        actor: Actor,
        migration_id: str | None = None,
    ) -> dict[str, Any]:
        """Return the durable migration report for `(tenant_id, agent_id)` (or status='none')."""
        if not actor.can_access_tenant(tenant_id):
            raise PermissionDeniedError(
                f"Actor {actor.user_id!r} is not authorized to view migration reports for tenant {tenant_id!r}"
            )

        with self._lock:
            if migration_id is not None:
                mig_row = self._conn.execute(
                    """SELECT * FROM migrations
                       WHERE migration_id = ? AND tenant_id = ? AND agent_id = ?""",
                    (migration_id, tenant_id, agent_id),
                ).fetchone()
            else:
                mig_row = self._conn.execute(
                    """SELECT * FROM migrations
                       WHERE tenant_id = ? AND agent_id = ?
                       ORDER BY updated_at DESC, rowid DESC LIMIT 1""",
                    (tenant_id, agent_id),
                ).fetchone()

            if mig_row is None:
                return {"status": "none", "tenant_id": tenant_id, "agent_id": agent_id}

            mid = mig_row["migration_id"]
            approvals = [
                {
                    "approval_kind": r["approval_kind"],
                    "approved_by": r["approved_by"],
                    "actor_role": r["actor_role"],
                    "paid_import_approved": bool(r["paid_import_approved"]),
                    "notes": r["notes"],
                    "approved_at": r["approved_at"],
                }
                for r in self._conn.execute(
                    "SELECT * FROM migration_approvals WHERE migration_id = ? ORDER BY id ASC",
                    (mid,),
                ).fetchall()
            ]
            ver_row = self._conn.execute(
                """SELECT report_json FROM migration_verifications
                   WHERE migration_id = ? ORDER BY id DESC LIMIT 1""",
                (mid,),
            ).fetchone()
            rollback_rows = self._conn.execute(
                "SELECT report_json FROM migration_rollbacks WHERE migration_id = ? ORDER BY id ASC",
                (mid,),
            ).fetchall()
            event_rows = self._conn.execute(
                "SELECT * FROM migration_events WHERE migration_id = ? ORDER BY id ASC",
                (mid,),
            ).fetchall()

        copy_summary = json.loads(mig_row["copy_summary_json"]) if mig_row["copy_summary_json"] else None
        if copy_summary is not None:
            copy_summary["duplicate_imports_prevented"] = int(mig_row["duplicate_imports_prevented"])
            copy_summary["duplicate_paid_ops_prevented"] = int(mig_row["duplicate_paid_ops_prevented"])

        return {
            "status": mig_row["status"],
            "migration_id": mid,
            "tenant_id": tenant_id,
            "agent_id": agent_id,
            "source_engine": mig_row["source_engine"],
            "target_engine": mig_row["target_engine"],
            "source_namespace": mig_row["source_namespace"],
            "target_namespace": mig_row["target_namespace"],
            "plan": json.loads(mig_row["plan_json"]),
            "source_summary": json.loads(mig_row["source_summary_json"]),
            "approval": approvals[-1] if approvals else None,
            "approvals": approvals,
            "copy": copy_summary,
            "verification": json.loads(ver_row["report_json"]) if ver_row else None,
            "cutover": json.loads(mig_row["cutover_json"]) if mig_row["cutover_json"] else None,
            "rollbacks": [json.loads(r["report_json"]) for r in rollback_rows],
            "history": [
                {
                    "event_type": r["event_type"],
                    "actor_id": r["actor_id"],
                    "details": json.loads(r["details_json"]),
                    "created_at": r["created_at"],
                }
                for r in event_rows
            ],
            "created_at": mig_row["created_at"],
            "updated_at": mig_row["updated_at"],
        }
