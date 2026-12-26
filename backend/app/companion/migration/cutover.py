"""Explicit per-agent approval & fenced atomic cutover controller (Release B, Phase 5).

Enforces:
- Single-agent scope: sibling agents remain 100% untouched.
- Explicit per-agent approval AND passed independent verification report required.
- Atomic switch of reads, writes, workers, and manual actions TOGETHER in one transaction.
- Monotonic fencing epoch per `(tenant_id, agent_id)` so stale pre-cutover jobs are rejected
  (zero dual active writers!).
- Failed verification or rejected approval leaves the source engine completely intact.
"""

from __future__ import annotations

import os
import json
from dataclasses import asdict, is_dataclass
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ..agent_config import Actor, AgentConfigStore, PermissionDeniedError, check_writer_for_engine_switch
from .. import release_b_pg
from ..release_b_pg import PgTarget
from ._pgstore import PgConnection
from .planner import now_iso
from .verifier import VerificationReport


class CutoverBlockedError(RuntimeError):
    """Cutover refused due to missing/rejected approval, failed verification, or scope mismatch."""


class StaleEpochError(RuntimeError):
    """Rejected write/job because its fencing epoch or namespace predates the active cutover."""


@dataclass(frozen=True)
class CutoverApproval:
    migration_id: str
    tenant_id: str
    agent_id: str
    approved: bool
    approved_by: str
    actor_role: str
    approved_at: str = field(default_factory=now_iso)
    notes: str = ""


@dataclass(frozen=True)
class AgentRoutingState:
    tenant_id: str
    agent_id: str
    active_engine: str
    active_namespace: str
    fencing_epoch: int
    reads_namespace: str
    writes_namespace: str
    workers_namespace: str
    manual_actions_namespace: str
    previous_engine: str | None = None
    previous_namespace: str | None = None
    active_migration_id: str | None = None
    cutover_at: str | None = None
    rollback_until: str | None = None
    snapshot_purged_at: str | None = None
    updated_at: str = field(default_factory=now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tenant_id": self.tenant_id,
            "agent_id": self.agent_id,
            "active_engine": self.active_engine,
            "active_namespace": self.active_namespace,
            "fencing_epoch": self.fencing_epoch,
            "reads_namespace": self.reads_namespace,
            "writes_namespace": self.writes_namespace,
            "workers_namespace": self.workers_namespace,
            "manual_actions_namespace": self.manual_actions_namespace,
            "previous_engine": self.previous_engine,
            "previous_namespace": self.previous_namespace,
            "active_migration_id": self.active_migration_id,
            "cutover_at": self.cutover_at,
            "rollback_until": self.rollback_until,
            "snapshot_purged_at": self.snapshot_purged_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class FencedJob:
    job_id: str
    tenant_id: str
    agent_id: str
    epoch: int
    target_namespace: str
    kind: str = "write"


@dataclass(frozen=True)
class CutoverResult:
    migration_id: str
    tenant_id: str
    agent_id: str
    applied: bool
    previous_engine: str
    previous_namespace: str
    active_engine: str
    active_namespace: str
    fencing_epoch: int
    rollback_until: str | None
    routing_state: AgentRoutingState


def _plain(value: Any) -> Any:
    return asdict(value) if is_dataclass(value) else value


class CutoverController:
    """Durable SQLite-backed per-agent routing, approval, fencing, and audit controller."""

    def __init__(self, path: str | Path = ":memory:"):
        self._lock = threading.RLock()
        self.crash_hook = None   # tests only: called with the stage name at each crash point
        if not isinstance(path, (str, os.PathLike, PgTarget)):
            raise TypeError(f"CutoverController path must be a str or PathLike, got {type(path).__name__}")
        self._pg: PgConnection | None = None
        if isinstance(path, PgTarget):
            self._pg, self._path = PgConnection(path, "cutover"), f"postgres:{path.schema}"
            self._conn = self._pg
            return
        self._path = str(path)
        if self._path == ":memory:":
            self._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        else:
            release_b_pg.require_local_allowed("CutoverController")
            p = Path(self._path)
            p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(p), check_same_thread=False, isolation_level=None)
            try:
                p.chmod(0o600)
            except OSError:
                pass
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                PRAGMA foreign_keys = ON;
                PRAGMA secure_delete = ON;
                CREATE TABLE IF NOT EXISTS agent_routing_state (
                    tenant_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, agent_id)
                );
                -- One row per cutover attempt, committed before anything changes. The settings store is a
                -- separate database, so a crash between the two leaves this row 'pending' and start-up
                -- recovery (recover_incomplete) puts the settings back.
                CREATE TABLE IF NOT EXISTS cutover_intents (
                    intent_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    migration_id TEXT NOT NULL,
                    target_engine TEXT NOT NULL,
                    previous TEXT NOT NULL,
                    state TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    finished_at TEXT
                );
                CREATE TABLE IF NOT EXISTS migration_audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    migration_id TEXT,
                    actor_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    details TEXT NOT NULL,
                    created_at TEXT NOT NULL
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

    def _audit(
        self,
        conn: sqlite3.Connection,
        *,
        tenant_id: str,
        agent_id: str,
        migration_id: str | None,
        actor_id: str,
        action: str,
        details: dict[str, Any],
    ) -> None:
        conn.execute(
            """INSERT INTO migration_audit_log
               (tenant_id, agent_id, migration_id, actor_id, action, details, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (tenant_id, agent_id, migration_id, actor_id, action, json.dumps(details), now_iso()),
        )

    def register_agent(
        self,
        *,
        tenant_id: str,
        agent_id: str,
        engine: str,
        namespace: str,
        initial_epoch: int = 1,
    ) -> AgentRoutingState:
        """Seed the routing table for an existing agent (no-op if caller re-reads via get_state)."""
        ts = now_iso()
        state = AgentRoutingState(
            tenant_id=tenant_id,
            agent_id=agent_id,
            active_engine=engine,
            active_namespace=namespace,
            fencing_epoch=initial_epoch,
            reads_namespace=namespace,
            writes_namespace=namespace,
            workers_namespace=namespace,
            manual_actions_namespace=namespace,
            updated_at=ts,
        )
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO agent_routing_state (tenant_id, agent_id, payload)
                   VALUES (?, ?, ?)
                   ON CONFLICT(tenant_id, agent_id) DO NOTHING""",
                (tenant_id, agent_id, json.dumps(state.to_dict())),
            )
            return self._load_state_conn(conn, tenant_id, agent_id)

    def _load_state_conn(self, conn: sqlite3.Connection, tenant_id: str, agent_id: str) -> AgentRoutingState:
        row = conn.execute(
            "SELECT payload FROM agent_routing_state WHERE tenant_id = ? AND agent_id = ?",
            (tenant_id, agent_id),
        ).fetchone()
        if not row:
            raise CutoverBlockedError(f"Agent routing state not found for ({tenant_id}, {agent_id})")
        d = json.loads(row["payload"])
        return AgentRoutingState(
            tenant_id=d["tenant_id"],
            agent_id=d["agent_id"],
            active_engine=d["active_engine"],
            active_namespace=d["active_namespace"],
            fencing_epoch=int(d["fencing_epoch"]),
            reads_namespace=d["reads_namespace"],
            writes_namespace=d["writes_namespace"],
            workers_namespace=d["workers_namespace"],
            manual_actions_namespace=d["manual_actions_namespace"],
            previous_engine=d.get("previous_engine"),
            previous_namespace=d.get("previous_namespace"),
            active_migration_id=d.get("active_migration_id"),
            cutover_at=d.get("cutover_at"),
            rollback_until=d.get("rollback_until"),
            snapshot_purged_at=d.get("snapshot_purged_at"),
            updated_at=d.get("updated_at", now_iso()),
        )

    def get_state(self, tenant_id: str, agent_id: str) -> AgentRoutingState:
        with self._lock:
            return self._load_state_conn(self._conn, tenant_id, agent_id)

    def save_state_internal(
        self,
        state: AgentRoutingState,
        *,
        migration_id: str | None,
        actor_id: str,
        action: str,
        details: dict[str, Any],
    ) -> None:
        with self._tx() as conn:
            conn.execute(
                """UPDATE agent_routing_state SET payload = ?
                   WHERE tenant_id = ? AND agent_id = ?""",
                (json.dumps(state.to_dict()), state.tenant_id, state.agent_id),
            )
            self._audit(
                conn,
                tenant_id=state.tenant_id,
                agent_id=state.agent_id,
                migration_id=migration_id,
                actor_id=actor_id,
                action=action,
                details=details,
            )

    def execute_cutover(
        self,
        *,
        tenant_id: str,
        agent_id: str,
        target_engine: str,
        report: VerificationReport,
        approval: CutoverApproval | None,
        actor: Actor,
        rollback_window_hours: int = 168,
        expected_epoch: int | None = None,
        config_store: AgentConfigStore | None = None,
        cutover_at: str | None = None,
        require_config_switch: bool = False,
        expected_config: dict[str, Any] | None = None,
    ) -> CutoverResult:
        """Atomically switch reads, writes, workers, and manual actions for ONE agent.

        require_config_switch: the live chat picks an agent's engine from its saved settings alone, so a
        live migration must pass True. Then a missing settings row, or a switch that leaves the saved engine
        anything but the target, refuses the cutover (nothing is said to be "cut over" that chat won't use).

        Refuses cutover and leaves the source engine 100% intact if:
        - actor lacks permission for `tenant_id`
        - approval is missing, rejected, or scoped to a different migration/agent/tenant
        - verification report failed or does not match migration/agent/tenant
        - fencing epoch does not match `expected_epoch`
        """
        if not actor.can_edit_agent(tenant_id):
            raise PermissionDeniedError("Actor is not authorized to cut over this agent")

        if approval is None:
            self._record_rejection(tenant_id, agent_id, report.migration_id, actor.user_id, "missing_approval")
            raise CutoverBlockedError("Explicit per-agent approval is required before cutover")

        if (
            approval.migration_id != report.migration_id
            or approval.tenant_id != tenant_id
            or approval.agent_id != agent_id
        ):
            self._record_rejection(tenant_id, agent_id, report.migration_id, actor.user_id, "approval_scope_mismatch")
            raise CutoverBlockedError("Approval does not match (migration_id, tenant_id, agent_id)")

        if not approval.approved:
            self._record_rejection(tenant_id, agent_id, report.migration_id, actor.user_id, "approval_rejected")
            raise CutoverBlockedError("Cutover approval was explicitly rejected; source engine remains intact")

        if report.tenant_id != tenant_id or report.agent_id != agent_id:
            self._record_rejection(tenant_id, agent_id, report.migration_id, actor.user_id, "report_scope_mismatch")
            raise CutoverBlockedError("Verification report does not match (tenant_id, agent_id)")

        if not report.passed:
            self._record_rejection(
                tenant_id,
                agent_id,
                report.migration_id,
                actor.user_id,
                f"verification_failed:{','.join(report.failure_reasons)}",
            )
            raise CutoverBlockedError(
                f"Verification failed; cutover blocked: {', '.join(report.failure_reasons)}"
            )

        ts = cutover_at or now_iso()
        rb_dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if rb_dt.tzinfo is None:
            rb_dt = rb_dt.replace(tzinfo=timezone.utc)
        rollback_until = (rb_dt + timedelta(hours=rollback_window_hours)).isoformat()

        # Pre-check AgentConfigStore before mutating routing state.
        existing_cfg = None
        if config_store is not None:
            existing_cfg = config_store.get_agent_config_internal(tenant_id, agent_id)

        if expected_config is not None:
            if existing_cfg is None:
                self._record_rejection(tenant_id, agent_id, report.migration_id, actor.user_id,
                                       "staged_config_missing")
                raise CutoverBlockedError("Staged settings are missing; re-prepare and re-approve the migration")
            for field_name in ("config_version", "writer_model_id", "reply_model_id", "memory_enabled"):
                if field_name in expected_config and getattr(existing_cfg, field_name) != expected_config[field_name]:
                    self._record_rejection(tenant_id, agent_id, report.migration_id, actor.user_id,
                                           f"staged_config_changed:{field_name}")
                    raise CutoverBlockedError(
                        f"Selected character settings changed ({field_name}) since approval; "
                        "re-prepare and re-approve the migration"
                    )

        if require_config_switch:
            if config_store is None or existing_cfg is None:
                self._record_rejection(tenant_id, agent_id, report.migration_id, actor.user_id,
                                       "destination_settings_missing")
                raise CutoverBlockedError("No saved settings for this agent: the chat would not switch engines")
            if existing_cfg.engine == target_engine:
                self._record_rejection(tenant_id, agent_id, report.migration_id, actor.user_id,
                                       "already_on_target")
                raise CutoverBlockedError("This agent's saved settings already use the target engine")

        if config_store is not None and existing_cfg is not None and target_engine != "card":
            policy = config_store.get_policy_internal(tenant_id)
            writer_err = check_writer_for_engine_switch(existing_cfg, policy, target_engine)
            if writer_err is not None:
                self._record_rejection(tenant_id, agent_id, report.migration_id, actor.user_id,
                                       "invalid_memory_writer")
                raise CutoverBlockedError(writer_err)

        patch: dict[str, Any] = {}
        if config_store is not None and existing_cfg is not None:
            patch = {"engine": target_engine}
            if target_engine == "mem0_oss":
                default_mode = "per_exchange"
                prev_default_mode = "per_exchange" if existing_cfg.engine == "mem0_oss" else "hybrid_batch"
                if (
                    existing_cfg.extraction_timing.mode == prev_default_mode
                    and existing_cfg.extraction_timing.batch_size is None
                    and existing_cfg.extraction_timing.inactivity_seconds is None
                    and existing_cfg.extraction_timing.max_delay_seconds is None
                ):
                    patch["extraction_timing"] = {
                        "mode": default_mode,
                        "batch_size": None,
                        "inactivity_seconds": None,
                        "max_delay_seconds": None,
                    }

        intent_id = f"ci_{uuid.uuid4().hex}"
        previous = {key: _plain(getattr(existing_cfg, key)) for key in patch} if patch else {}
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO cutover_intents VALUES (?,?,?,?,?,?,'pending',?,NULL)",
                (intent_id, tenant_id, agent_id, report.migration_id, target_engine,
                 json.dumps(previous), now_iso()),
            )
        self._crash_point("intent_written")

        switched = None
        try:
            with self._tx() as conn:
                current = self._load_state_conn(conn, tenant_id, agent_id)
                if expected_epoch is not None and current.fencing_epoch != expected_epoch:
                    raise StaleEpochError(
                        f"Stale fencing epoch: expected {expected_epoch}, current is {current.fencing_epoch}"
                    )
                if current.active_namespace != report.source_namespace:
                    raise CutoverBlockedError(
                        f"Source namespace mismatch: active is {current.active_namespace!r}, "
                        f"report source is {report.source_namespace!r}"
                    )

                new_epoch = current.fencing_epoch + 1
                new_state = AgentRoutingState(
                    tenant_id=tenant_id,
                    agent_id=agent_id,
                    active_engine=target_engine,
                    active_namespace=report.target_namespace,
                    fencing_epoch=new_epoch,
                    reads_namespace=report.target_namespace,
                    writes_namespace=report.target_namespace,
                    workers_namespace=report.target_namespace,
                    manual_actions_namespace=report.target_namespace,
                    previous_engine=current.active_engine,
                    previous_namespace=current.active_namespace,
                    active_migration_id=report.migration_id,
                    cutover_at=ts,
                    rollback_until=rollback_until,
                    snapshot_purged_at=None,
                    updated_at=ts,
                )

                # Switch AgentConfigStore for ONLY this agent before committing SQLite routing tx.
                if patch:
                    switched = config_store.update_agent_config(
                        tenant_id,
                        agent_id,
                        patch,
                        actor,
                        expected_version=existing_cfg.config_version,
                        allow_engine_switch=True,
                    )
                    if require_config_switch and switched.engine != target_engine:
                        raise CutoverBlockedError("The saved settings did not switch to the target engine")
                    self._crash_point("config_switched")

                conn.execute(
                    "UPDATE agent_routing_state SET payload = ? WHERE tenant_id = ? AND agent_id = ?",
                    (json.dumps(new_state.to_dict()), tenant_id, agent_id),
                )
                # Same transaction as the routing switch: the journal says 'committed' only if routing did.
                conn.execute("UPDATE cutover_intents SET state='committed', finished_at=? WHERE intent_id=?",
                             (now_iso(), intent_id))
                self._audit(
                    conn,
                    tenant_id=tenant_id,
                    agent_id=agent_id,
                    migration_id=report.migration_id,
                    actor_id=actor.user_id,
                    action="migration.cutover_completed",
                    details={
                        "previous_engine": current.active_engine,
                        "previous_namespace": current.active_namespace,
                        "active_engine": target_engine,
                        "active_namespace": report.target_namespace,
                        "fencing_epoch": new_epoch,
                        "approved_by": approval.approved_by,
                        "rollback_until": rollback_until,
                    },
                )
        except BaseException:
            # The settings store commits on its own, so put it back if routing did not commit.
            # A killed process skips this; recover_incomplete() does it at the next start-up.
            if switched is not None:
                config_store.update_agent_config(
                    tenant_id,
                    agent_id,
                    previous,
                    actor,
                    expected_version=switched.config_version,
                    allow_engine_switch=True,
                    allow_legacy_rollback=(previous.get("engine") == "card"),
                )
            with self._tx() as conn:
                conn.execute("UPDATE cutover_intents SET state='rolled_back', finished_at=? WHERE intent_id=?",
                             (now_iso(), intent_id))
            raise
        self._crash_point("routing_committed")

        return CutoverResult(
            migration_id=report.migration_id,
            tenant_id=tenant_id,
            agent_id=agent_id,
            applied=True,
            previous_engine=current.active_engine,
            previous_namespace=current.active_namespace,
            active_engine=target_engine,
            active_namespace=report.target_namespace,
            fencing_epoch=new_epoch,
            rollback_until=rollback_until,
            routing_state=new_state,
        )

    def _crash_point(self, stage: str) -> None:
        """Crash tests kill the process here (crash_hook is None in production)."""
        if self.crash_hook is not None:
            self.crash_hook(stage)

    def pending_intents(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM cutover_intents WHERE state='pending' ORDER BY created_at").fetchall()
        return [dict(r) for r in rows]

    def recover_incomplete(self, config_store: AgentConfigStore, actor: Actor) -> list[str]:
        """Start-up recovery: a cutover the process died inside is undone, so settings and routing agree.

        Routing never changed for a 'pending' intent (its commit flips the intent in the same transaction),
        so only the settings store can be ahead. It is put back to the values saved in the intent.
        """
        recovered: list[str] = []
        for intent in self.pending_intents():
            previous = json.loads(intent["previous"])
            cfg = config_store.get_agent_config_internal(intent["tenant_id"], intent["agent_id"])
            if cfg is not None and previous and any(_plain(getattr(cfg, k)) != v for k, v in previous.items()):
                config_store.update_agent_config(
                    intent["tenant_id"], intent["agent_id"], previous, actor,
                    expected_version=cfg.config_version, allow_engine_switch=True,
                    allow_legacy_rollback=(previous.get("engine") == "card"))
            with self._tx() as conn:
                conn.execute("UPDATE cutover_intents SET state='recovered', finished_at=? WHERE intent_id=?",
                             (now_iso(), intent["intent_id"]))
                self._audit(conn, tenant_id=intent["tenant_id"], agent_id=intent["agent_id"],
                            migration_id=intent["migration_id"], actor_id=actor.user_id,
                            action="migration.cutover_recovered_after_crash", details={"intent": intent["intent_id"]})
            recovered.append(intent["intent_id"])
        return recovered

    def _record_rejection(
        self,
        tenant_id: str,
        agent_id: str,
        migration_id: str,
        actor_id: str,
        reason: str,
    ) -> None:
        with self._tx() as conn:
            self._audit(
                conn,
                tenant_id=tenant_id,
                agent_id=agent_id,
                migration_id=migration_id,
                actor_id=actor_id,
                action="migration.cutover_blocked",
                details={"reason": reason},
            )

    def assert_writer_epoch(
        self,
        tenant_id: str,
        agent_id: str,
        epoch: int,
        *,
        namespace: str | None = None,
    ) -> AgentRoutingState:
        """Reject any stale pre-cutover writer (enforces zero dual active writers)."""
        state = self.get_state(tenant_id, agent_id)
        if epoch != state.fencing_epoch:
            raise StaleEpochError(
                f"Stale job rejected for ({tenant_id}, {agent_id}): job epoch {epoch} != active epoch {state.fencing_epoch}"
            )
        if namespace is not None and namespace != state.writes_namespace:
            raise StaleEpochError(
                f"Stale namespace rejected for ({tenant_id}, {agent_id}): "
                f"job target {namespace!r} != active writes_namespace {state.writes_namespace!r}"
            )
        return state

    def assert_job_fenced(self, job: FencedJob) -> AgentRoutingState:
        state = self.get_state(job.tenant_id, job.agent_id)
        if job.epoch != state.fencing_epoch:
            raise StaleEpochError(
                f"Stale {job.kind} job {job.job_id!r} rejected: epoch {job.epoch} != {state.fencing_epoch}"
            )
        surface_ns = {
            "read": state.reads_namespace,
            "write": state.writes_namespace,
            "worker": state.workers_namespace,
            "manual": state.manual_actions_namespace,
        }.get(job.kind, state.writes_namespace)
        if job.target_namespace != surface_ns:
            raise StaleEpochError(
                f"Stale {job.kind} job {job.job_id!r} rejected: "
                f"namespace {job.target_namespace!r} != {surface_ns!r}"
            )
        return state

    def list_audit_events(self, tenant_id: str, agent_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if agent_id is not None:
                rows = self._conn.execute(
                    """SELECT * FROM migration_audit_log
                       WHERE tenant_id = ? AND agent_id = ? ORDER BY id ASC""",
                    (tenant_id, agent_id),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM migration_audit_log WHERE tenant_id = ? ORDER BY id ASC",
                    (tenant_id,),
                ).fetchall()
        return [
            {
                "id": r["id"],
                "tenant_id": r["tenant_id"],
                "agent_id": r["agent_id"],
                "migration_id": r["migration_id"],
                "actor_id": r["actor_id"],
                "action": r["action"],
                "details": json.loads(r["details"]),
                "created_at": r["created_at"],
            }
            for r in rows
        ]
