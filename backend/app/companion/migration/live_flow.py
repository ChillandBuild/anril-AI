"""Live Card V1 -> Mem0 OSS Native migration of ONE agent, as the operator routes run it.

What the chat actually uses decides "migrated": the live chat picks an agent's engine from its saved
Release B settings alone (release_b_runtime.owns_agent). So the flow is:

  prepare   preflight (nothing spent) -> stage the destination settings pinned to 'card' (chat keeps
            serving Card V1) -> record the plan the admin approves.
  approve   the admin approves the plan's fingerprint, the retrieval probes, and one embedding-call cap
            that covers import + verification + a bounded allowance for facts written meanwhile.
  execute   preflight again (before the approval is used) -> encrypted recovery snapshot -> copy
            (infer=False, zero LLM) -> catch-up from the live Card V1 table -> verify through the real
            engine with negative controls (another person, agent and client) -> durable re-read ->
            switch the saved engine card -> mem0_oss -> catch-up again -> prove the chat resolver
            now picks Mem0 (fresh settings store too, as after a restart). A failed proof switches back.
  catch_up  re-reads Card V1 and applies what changed since the copy (deletions always win).
  rollback  writes every post-switch change (new, changed and deleted facts) back into Card V1, then
            pins the settings to 'card' again.

Worked example: Jothidar AI (230 active Card V1 facts, 3 closed). prepare: 230 import embeddings, 3
probes x 4 verification embeddings = 12, allowance 23 -> cap 265. execute copies 230, catch-up sees one
fact a person added mid-copy (1 embedding) and one fact a person deleted (removed from Mem0), verify
passes, the engine flips, and a chat from user 48213 now reads Mem0.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import logging
import os
import threading
import time
import uuid as _uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Container, Callable, Mapping, Sequence

from .. import config_catalog as catalog
from ..agent_config import Actor, AgentConfigStore, PermissionDeniedError
from ..gateway.budget_sync import ensure_budget
from ..release_b_engines.contract import Owner, ProviderCallBlocked, ProviderCallUncertain, WriterSelection
from ..release_b_engines.jobs import RESOLVED_FOR_REPLAY, REVIEWED_ROLLBACK_JOB_CODE
from ..release_b_engines.provider_calls import GatewayProviderCalls, reservation_bound_pico
from .planner import MemoryRecord, normalize_text, now_iso
from .reviewed_import import (
    REVIEWED_SOURCE_KIND,
    CardV1SourceForbiddenError,
    DatasetIntegrityError,
    ReviewedDataset,
    assert_not_card_v1,
    import_reviewed_memories,
    load_reviewed_dataset,
    parse_aware_iso,
    read_catchup_turns,
    run_incremental_catchup,
)

logger = logging.getLogger(__name__)

SNAPSHOT_KEY_ENV = "ANRIL_MIGRATION_SNAPSHOT_KEY"
NEGATIVE_CONTROL_KINDS = ("other_person", "other_agent", "other_client")
VERIFY_EMBEDS_PER_PROBE = 1 + len(NEGATIVE_CONTROL_KINDS)
CARD_V1_SECTIONS = ("profile", "people", "life", "preferences", "threads")
CARD_V1_MAX_TEXT = 300


# A migration in one of these states may be (or may have been) serving chat from Mem0: only it can be
# caught up or rolled back, and no other migration of the same agent may start meanwhile.
MEM0_SIDE_STATES = ("switching", "cut_over", "rolling_back")
# States a migration may be (re)run from with a fresh approval.
RUNNABLE_STATES = ("previewed", "partial_failure", "failed", "verification_failed",
                   "switch_not_proven_rolled_back", "rolled_back")
# A copy removed only because its person may not be kept right now; copied again once that changes.
EXCLUDED_IN_SOURCE = "excluded_in_source"
_CARD_FACT_NS = _uuid.UUID("6f1c2b84-6d1e-4c4f-9c0e-9b1f3c2a7d10")
_WIN_LOCKS: dict[str, threading.Lock] = {}


class MigrationBusyError(RuntimeError):
    """Another migration step for this agent is running right now (one at a time per agent)."""


class MigrationStateError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class MigrationPreflightError(RuntimeError):
    """Something the migration needs is missing. Nothing was spent and the approval was not used."""

    def __init__(self, reasons: Sequence[str]) -> None:
        self.reasons = tuple(reasons)
        super().__init__("Migration preflight failed: " + ", ".join(self.reasons))


class MigrationProviderCalls(GatewayProviderCalls):
    """Embedding calls for a migration, through the real gateway and spending ledger.

    The agent's saved engine is still 'card' while memories are copied (the chat must keep serving Card V1),
    so the normal engine check would refuse every call. Here the call is priced and budgeted as the target
    engine's own, on the condition that the saved engine is the legacy one or the target and that the
    client's policy allows the target. No writer (LLM) call is ever allowed.
    """

    def _settings(self):
        policy = self.config_store.get_policy_internal(self.owner.tenant_id)
        agent = self.config_store.get_agent_config_internal(self.owner.tenant_id, self.owner.agent_id)
        if policy is None or agent is None:
            raise ProviderCallBlocked("configuration_required", "No saved policy or destination settings")
        if agent.engine not in (self.engine, *catalog.LEGACY_ENGINES):
            raise ProviderCallBlocked("engine_mismatch", "The agent's engine changed; this migration is stale")
        if self.engine not in policy.allowed_engines:
            raise ProviderCallBlocked("engine_not_allowed", "The client's policy does not allow the target engine")
        if self.ledger is not None:
            ensure_budget(self.ledger, policy)
        return policy, dataclasses.replace(agent, engine=self.engine)

    def write(self, *args: Any, **kwargs: Any):
        raise ProviderCallBlocked("migration_no_llm", "A migration copies facts as they are; no writer call")


class MigrationSpendMeter:
    """One cap over every paid embedding of a migration run: import, catch-up and verification.

    attempts  calls that entered the gateway (counted before sending; the cap applies to these)
    receipts  calls the provider answered (the ledger settled them from the provider's own usage)
    blocked   refused before anything was sent (budget, policy, price, credential)
    uncertain sent, but the outcome is unknown (never resent under the same key)
    """

    def __init__(self, cap: int) -> None:
        self.cap = int(cap)
        self.attempts = self.receipts = self.blocked = self.uncertain = 0
        self.cost_pico = 0
        self.by_phase: dict[str, dict[str, int]] = {}
        self.phase = "import"
        self._lock = threading.Lock()

    def _bump(self, key: str, cost: int = 0) -> None:
        bucket = self.by_phase.setdefault(self.phase, {"attempts": 0, "receipts": 0, "blocked": 0, "uncertain": 0})
        bucket[key] += 1
        if cost:
            bucket["cost_pico"] = bucket.get("cost_pico", 0) + cost

    def wrap(self, inner: GatewayProviderCalls) -> "_MeteredCalls":
        return _MeteredCalls(self, inner)

    def to_dict(self) -> dict[str, Any]:
        return {"cap": self.cap, "attempts": self.attempts, "provider_receipts": self.receipts,
                "blocked_before_sending": self.blocked, "uncertain": self.uncertain,
                "receipts_cost_usd": self.cost_pico / 1e12, "by_phase": self.by_phase}


class _MeteredCalls:
    def __init__(self, meter: MigrationSpendMeter, inner: GatewayProviderCalls) -> None:
        self._meter, self._inner = meter, inner

    def embed(self, text: str, *, kind: str, idempotency_key: str):
        m = self._meter
        with m._lock:
            if m.attempts + 1 > m.cap:
                raise ProviderCallBlocked("paid_calls_over_approval", "More paid calls than were approved")
            m.attempts += 1
            m._bump("attempts")
        try:
            vector = self._inner.embed(text, kind=kind, idempotency_key=idempotency_key)
        except ProviderCallUncertain:
            with m._lock:
                m.uncertain += 1
                m._bump("uncertain")
            raise
        except ProviderCallBlocked:
            with m._lock:
                m.blocked += 1
                m._bump("blocked")
            raise
        cost = 0
        if self._inner.calls and self._inner.calls[-1].get("outcome") == "ok":
            cost = int(self._inner.calls[-1].get("cost_pico") or 0)
        with m._lock:
            m.receipts += 1
            m.cost_pico += cost
            m._bump("receipts", cost)
        return vector

    def write(self, *args: Any, **kwargs: Any):
        raise ProviderCallBlocked("migration_no_llm", "A migration copies facts as they are; no writer call")


# --- catch-up: what changed in Card V1 since it was copied ----------------------------------------

def _text_tag(text: str) -> str:
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()[:16]


def build_catch_up_events(checkpoint_rows: Sequence[dict[str, Any]], snapshot: Any, *, tombstones: frozenset[str],
                          at_iso: str, removals: dict[str, int] | None = None) -> list[Any]:
    """Delta events that bring the copy in line with Card V1 as it is now.

    A fact written to Card V1 during the copy -> upsert. A fact whose text changed -> correction. A copied
    fact that Card V1 deleted (rows are hard-deleted), closed, suppressed or whose person is excluded
    -> delete. A fact the migration already tombstoned is never brought back. Event ids are derived from
    the record, its text and how many times catch-up already removed it (`removals`), so running catch-up
    twice applies each change once, while a person excluded for a while (a forget request pending) is removed and copied again as often as that changes. Only a person's exclusion is undone
    later; a fact Card V1 deleted, closed, suppressed or let expire is tombstoned for good.
    """
    from .live_importer import LiveDeltaEvent, _is_closed_record, same_text

    cp = {str(r["source_record_id"]): r for r in checkpoint_rows}
    now_ids = {r.record_id for r in snapshot.records}
    excluded_clients = set(getattr(snapshot, "excluded_clients", ()) or ())
    removals = removals or {}
    events: list[Any] = []
    for rec in snapshot.records:
        row = cp.get(rec.record_id)
        copied = bool(row and row.get("target_mem0_id"))
        g = removals.get(rec.record_id, 0)
        gone_for_good = (rec.deleted or rec.suppressed or _is_closed_record(rec) or rec.is_expired(at_iso))
        excluded = rec.client_id in excluded_clients
        if gone_for_good or excluded:
            if copied:
                reason = ("closed_in_source" if _is_closed_record(rec) else "expired_in_source"
                          if rec.is_expired(at_iso) else "deleted_in_source" if (rec.deleted or rec.suppressed)
                          else EXCLUDED_IN_SOURCE)
                events.append(LiveDeltaEvent(event_id=f"cu:{rec.record_id}:del:{reason}:g{g}", event_type="delete",
                                             client_id=rec.client_id, source_record_id=rec.record_id, reason=reason))
            continue
        if rec.record_id in tombstones:
            continue
        if not copied:
            events.append(LiveDeltaEvent(event_id=f"cu:{rec.record_id}:add:{_text_tag(rec.text)}:g{g}",
                                         event_type="upsert", client_id=rec.client_id,
                                         source_record_id=rec.record_id, record=rec))
        elif not same_text(row, rec.text):
            events.append(LiveDeltaEvent(event_id=f"cu:{rec.record_id}:fix:{_text_tag(rec.text)}:g{g}",
                                         event_type="correction", client_id=rec.client_id,
                                         source_record_id=rec.record_id, record=rec))
    for src_id, row in cp.items():
        if row.get("target_mem0_id") and src_id not in now_ids:
            events.append(LiveDeltaEvent(event_id=f"cu:{src_id}:del:gone:g{removals.get(src_id, 0)}",
                                         event_type="delete", client_id=str(row.get("client_id") or ""),
                                         source_record_id=src_id, reason="deleted_in_source"))
    return events


# --- Card V1 writes, used only by rollback ---------------------------------------------------------

class CardV1Store:
    """The live Card V1 facts table (companion_memory_facts, migration 249) for one agent's rollback.

    Card V1 never overwrites a fact: a changed fact closes the old row and adds a new one.
    """

    def __init__(self, db_factory: Callable[[], Any] | None = None) -> None:
        self._db_factory = db_factory

    def _db(self) -> Any:
        if self._db_factory is not None:
            return self._db_factory()
        from .. import store as companion_store
        return companion_store.get_supabase()

    def insert_fact(self, tenant_id: str, agent_id: str, end_user_id: str, text: str, *, section: str,
                    created_at: str | None, fact_id: str | None = None) -> str:
        """fact_id: a fixed id for this write, so a rollback re-run after a crash finds the row it already
        wrote instead of adding the fact twice."""
        if fact_id:
            found = (self._db().table("companion_memory_facts").select("id").eq("id", fact_id)
                     .eq("tenant_id", tenant_id).eq("companion_id", agent_id).limit(1).execute().data or [])
            if found:
                return str(found[0]["id"])
        row = {"tenant_id": tenant_id, "companion_id": agent_id, "end_user_id": end_user_id,
               "section": section if section in CARD_V1_SECTIONS else "life", "text": text, "status": "active"}
        if fact_id:
            row["id"] = fact_id
        if created_at:
            row["created_at"] = created_at
        data = self._db().table("companion_memory_facts").insert(row).execute().data or []
        if not data or not data[0].get("id"):
            raise RuntimeError("Card V1 did not return the new fact's id")
        return str(data[0]["id"])

    def close_fact(self, tenant_id: str, agent_id: str, fact_id: str, *, at_iso: str) -> None:
        (self._db().table("companion_memory_facts")
         .update({"status": "closed", "valid_to": at_iso[:10], "updated_at": at_iso})
         .eq("id", fact_id).eq("tenant_id", tenant_id).eq("companion_id", agent_id).execute())

    def delete_fact(self, tenant_id: str, agent_id: str, fact_id: str) -> None:
        (self._db().table("companion_memory_facts").delete()
         .eq("id", fact_id).eq("tenant_id", tenant_id).eq("companion_id", agent_id).execute())

    def mark_learned_before(self, tenant_id: str, agent_id: str, end_user_id: str, before_iso: str | None) -> str | None:
        """Card V1 learns a person's chat from its watermark on (memory_refresh, the 02:00 sweep). After a
        rollback the chat Mem0 already turned into memory must not be learned again, and the turns Mem0 never
        saved must still be learned: the watermark moves to the newest message older than `before_iso`
        (None: the newest message). It never moves back. Returns the watermark set, or None."""
        db = self._db()
        q = (db.table("companion_messages").select("created_at").eq("tenant_id", tenant_id)
             .eq("companion_id", agent_id).eq("end_user_id", end_user_id))
        if before_iso:
            q = q.lt("created_at", before_iso)
        rows = q.order("created_at", desc=True).limit(1).execute().data or []
        if not rows:
            return None
        mark = str(rows[0]["created_at"])
        cur = (db.table("companion_memory_state").select("last_message_at").eq("tenant_id", tenant_id)
               .eq("companion_id", agent_id).eq("end_user_id", end_user_id).limit(1).execute().data or [])
        if cur and cur[0].get("last_message_at") and str(cur[0]["last_message_at"]) >= mark:
            return str(cur[0]["last_message_at"])
        db.table("companion_memory_state").upsert(
            {"tenant_id": tenant_id, "companion_id": agent_id, "end_user_id": end_user_id,
             "last_message_at": mark, "failures": 0, "updated_at": now_iso()},
            on_conflict="companion_id,end_user_id").execute()
        return mark

    def forget_pending_people(self, tenant_id: str, agent_id: str) -> set[str]:
        """People whose Card V1 forget request is still being retried (companion_memory_state.forget_pending)."""
        rows = (self._db().table("companion_memory_state").select("end_user_id, forget_pending")
                .eq("tenant_id", tenant_id).eq("companion_id", agent_id).execute().data or [])
        return {str(r["end_user_id"]) for r in rows if r.get("forget_pending")}

    def memory_scope(self, tenant_id: str) -> str:
        """'character' (each character remembers on its own, the default) or 'business' (shared)."""
        rows = (self._db().table("companion_tenant_settings").select("memory_scope").eq("tenant_id", tenant_id)
                .limit(1).execute().data or [])
        return str(rows[0].get("memory_scope") or "character") if rows else "character"

    def unlearned_turns(self, tenant_id: str, agent_id: str, end_user_id: str, before_iso: str) -> list[dict[str, Any]]:
        """The chat turns Card V1 has not learned yet (after its watermark and after any "delete my chat
        history" cut-off), sent before `before_iso`, oldest first, as user/assistant pairs."""
        db = self._db()
        state = (db.table("companion_memory_state").select("last_message_at").eq("tenant_id", tenant_id)
                 .eq("companion_id", agent_id).eq("end_user_id", end_user_id).limit(1).execute().data or [])
        person = (db.table("companion_end_users").select("chat_read_after").eq("tenant_id", tenant_id)
                  .eq("id", end_user_id).limit(1).execute().data or [])
        floor = max([str(v) for v in ((state[0].get("last_message_at") if state else None),
                                      (person[0].get("chat_read_after") if person else None)) if v] or [""])
        out: list[dict[str, Any]] = []
        offset, page = 0, 500
        while True:
            q = (db.table("companion_messages").select("id, role, content, created_at, conversation_id")
                 .eq("tenant_id", tenant_id).eq("companion_id", agent_id).eq("end_user_id", end_user_id)
                 .lt("created_at", before_iso))
            if floor:
                q = q.gt("created_at", floor)
            rows = q.order("created_at").range(offset, offset + page - 1).execute().data or []
            for m in rows:
                if m.get("role") == "user":
                    out.append({"id": str(m["id"]), "user": str(m.get("content") or ""), "assistant": "",
                                "observed_at": str(m["created_at"]), "conversation_id": m.get("conversation_id")})
                elif m.get("role") == "assistant" and out and not out[-1]["assistant"]:
                    out[-1]["assistant"] = str(m.get("content") or "")
            if len(rows) < page:
                return [t for t in out if t["user"].strip()]
            offset += page

    def facts_by_ids(self, tenant_id: str, agent_id: str, ids: Sequence[str]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for i in range(0, len(ids), 100):
            out += (self._db().table("companion_memory_facts").select("id, end_user_id, created_at, text")
                    .eq("tenant_id", tenant_id).eq("companion_id", agent_id).in_("id", list(ids[i:i + 100]))
                    .execute().data or [])
        return out

    def people(self, tenant_id: str, agent_id: str) -> set[str]:
        """Everyone who has a conversation with this agent (people new since the switch included)."""
        out: set[str] = set()
        offset, page = 0, 500
        while True:
            rows = (self._db().table("companion_conversations").select("end_user_id")
                    .eq("tenant_id", tenant_id).eq("companion_id", agent_id)
                    .range(offset, offset + page - 1).execute().data or [])
            out.update(str(r["end_user_id"]) for r in rows if r.get("end_user_id"))
            if len(rows) < page:
                return out
            offset += page


def _parse_ts(value: str) -> datetime:
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _card_text(text: str) -> tuple[str, bool]:
    clean = " ".join(str(text or "").split())
    if len(clean) <= CARD_V1_MAX_TEXT:
        return clean, False
    return clean[:CARD_V1_MAX_TEXT].rstrip(), True


# --- the runner ------------------------------------------------------------------------------------

@dataclasses.dataclass
class LiveMigrationContext:
    """Everything a live migration touches; in production all of it comes from the running Release B."""

    migration: Any                 # MigrationService (journal, approvals, cutover controller, source reader)
    config_store: AgentConfigStore
    gateway: Any
    ledger: Any
    engine: Any                    # the live Mem0ReleaseBEngine
    data_dir: Path | None            # None on Postgres: no file is kept on the server's own disk
    card_v1: CardV1Store | None
    pilot: Container[str] | None   # None = no pilot list; otherwise the client must be in it
    runtime_check: Callable[[str, dict], dict]   # the chat's own resolver: {"engine", "mode"} or {"error"}
    config_db_path: str | None = None            # re-opened fresh to prove the switch survives a restart
    config_target: Any = None                    # the same, on Postgres: the settings store's PgTarget
    target_engine_id: str = "mem0_oss"
    jobs: Any = None                             # the Release B save queue (JobQueue); rollback needs it
    lease_wait_seconds: float = 30.0             # how long rollback waits for a save that is running
    service: Any = None                          # the Release B MemoryService: Mem0 learns the turns Card V1 had not
    forgetting: Any = None                       # ForgettingStore: a "forget me" during a step wins
    source_kind: str = "card"                    # "reviewed_chat" for reviewed-chat migrations (forbids Card V1)
    forbid_card_v1_import: bool | None = None    # fail-closed guard; always True for reviewed_chat migrations
    reviewed_dataset: Any = None                 # ReviewedDataset or path/mapping when source_kind == "reviewed_chat"
    reviewed_backend: Any = None                 # optional ReviewedSourceBackend
    cutoff_at: str | None = None                 # ISO timestamp cutoff separating reviewed history from catch-up
    chat_db: Any = None                          # optional Supabase client for post-cutoff companion_messages
    chat_messages: Sequence[Mapping[str, Any]] | None = None  # optional injected post-cutoff chat messages

    def __post_init__(self) -> None:
        if self.reviewed_dataset is not None or self.reviewed_backend is not None or self.cutoff_at is not None:
            if self.source_kind == "card":
                self.source_kind = REVIEWED_SOURCE_KIND
        if self.source_kind == REVIEWED_SOURCE_KIND:
            if self.forbid_card_v1_import is False:
                raise CardV1SourceForbiddenError(
                    "forbid_card_v1_import cannot be disabled on a reviewed_chat migration"
                )
            self.forbid_card_v1_import = True
        elif self.forbid_card_v1_import is None:
            self.forbid_card_v1_import = False


class _ReviewedPreviewBackend:
    """Adapter allowing MigrationService.preview() (whose planner validates legacy engine tokens) to
    inspect a ReviewedSourceBackend without ever reading Card V1 / companion_memory_facts."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def read_snapshot(self, tenant_id: str, agent_id: str, source_engine: str, *, at_iso: str | None = None):
        return self._inner.read_snapshot(tenant_id, agent_id, REVIEWED_SOURCE_KIND, at_iso=at_iso)


def _snapshot_key() -> str | None:
    raw = os.getenv(SNAPSHOT_KEY_ENV, "").strip()
    return raw or None


def _config_snapshot(cfg: Any) -> dict[str, Any] | None:
    if cfg is None:
        return None
    return {
        "config_version": int(cfg.config_version),
        "writer_model_id": cfg.writer_model_id,
        "reply_model_id": cfg.reply_model_id,
        "memory_enabled": bool(cfg.memory_enabled),
    }


def _reply_route_check(gateway: Any, policy: Any, model_id: str, role: str) -> str | None:
    from ..gateway.interface import _route_for_model
    try:
        route = _route_for_model(model_id, policy, role)
        gateway._resolve_funding_and_credential(tenant_id=policy.tenant_id, route_id=route, policy=policy)
    except Exception as exc:
        return f"{role}_credential_missing:{type(exc).__name__}"
    return None


class LiveMigrationRunner:
    def __init__(self, ctx: LiveMigrationContext) -> None:
        self.ctx = ctx

    # helpers ---------------------------------------------------------------------------------------

    def _importer(self):
        from .live_importer import LiveMem0Importer
        mig = self.ctx.migration
        if mig.path == ":memory:":
            raise MigrationPreflightError(["migration_journal_not_on_disk"])
        return LiveMem0Importer(self.ctx.engine, checkpoint_path=mig.sibling_path("live_import"),
                                cutover_controller=mig.cutover_controller, register_owner=self._register_owner)

    def _register_owner(self, owner: Owner) -> None:
        if self.ctx.jobs is not None:
            self.ctx.jobs.register_owner(owner, self.ctx.target_engine_id)

    def _calls_factory(self, tenant_id: str, agent_id: str, meter: MigrationSpendMeter):
        target = self.ctx.target_engine_id

        def make(owner: Owner):
            # Billed to the migrating agent even for a negative-control look-up under another scope: the
            # other client's budget is never touched, and its settings are never needed.
            same = owner.tenant_id == tenant_id and owner.agent_id == agent_id
            billing = Owner(tenant_id, agent_id, owner.user_id if same else "migration-negative-control")
            inner = MigrationProviderCalls(self.ctx.gateway, self.ctx.config_store, billing, engine=target,
                                           ledger=self.ctx.ledger)
            return meter.wrap(inner)
        return make

    def _is_reviewed_mode(
        self,
        *,
        source_kind: str | None = None,
        forbid_card_v1_import: bool | None = None,
        reviewed_dataset: Any = None,
        cutoff_at: str | None = None,
        plan_dict: Mapping[str, Any] | None = None,
        row: Any = None,
    ) -> bool:
        effective_kind = source_kind or (plan_dict or {}).get("source_kind") or (plan_dict or {}).get("migration_origin")
        row_ns = dict(row).get("source_namespace") if row is not None else None
        if effective_kind is None and str(row_ns or "").startswith("reviewed_chat_"):
            effective_kind = REVIEWED_SOURCE_KIND
        if effective_kind is None:
            effective_kind = self.ctx.source_kind

        reviewed = (
            effective_kind == REVIEWED_SOURCE_KIND
            or reviewed_dataset is not None
            or cutoff_at is not None
            or self.ctx.source_kind == REVIEWED_SOURCE_KIND
            or self.ctx.reviewed_dataset is not None
            or self.ctx.reviewed_backend is not None
            or bool((plan_dict or {}).get("migration_origin") == REVIEWED_SOURCE_KIND)
        )
        if reviewed:
            if forbid_card_v1_import is False or self.ctx.forbid_card_v1_import is False:
                raise CardV1SourceForbiddenError(
                    "forbid_card_v1_import cannot be disabled on a reviewed_chat migration"
                )
            if source_kind is not None and source_kind != REVIEWED_SOURCE_KIND:
                raise CardV1SourceForbiddenError(
                    f"Card V1 source_kind={source_kind!r} is forbidden on a reviewed_chat migration"
                )
            return True
        if forbid_card_v1_import is True or self.ctx.forbid_card_v1_import is True:
            raise CardV1SourceForbiddenError(
                "forbid_card_v1_import=True forbids Card V1 migration sources; pass source_kind='reviewed_chat'"
            )
        return False

    def _reviewed_backend_for(
        self,
        tenant_id: str,
        agent_id: str,
        *,
        reviewed_dataset: Any = None,
        cutoff_at: str | None = None,
    ) -> tuple[ReviewedDataset, Any]:
        from .source_reader import DefaultCompanionSourceBackend, ReviewedSourceBackend

        ds_or_path = reviewed_dataset if reviewed_dataset is not None else self.ctx.reviewed_dataset
        backend = self.ctx.reviewed_backend
        if backend is None and isinstance(self.ctx.migration.source_backend, ReviewedSourceBackend):
            backend = self.ctx.migration.source_backend

        if ds_or_path is None and backend is None:
            raise CardV1SourceForbiddenError(
                "Card V1 source_backend is forbidden for reviewed_chat migrations; supply a reviewed dataset or ReviewedSourceBackend"
            )
        if isinstance(self.ctx.migration.source_backend, DefaultCompanionSourceBackend) and backend is None and ds_or_path is None:
            raise CardV1SourceForbiddenError(
                "DefaultCompanionSourceBackend (companion_memory_facts) is forbidden for reviewed_chat migrations"
            )

        effective_cutoff = cutoff_at or self.ctx.cutoff_at
        if isinstance(ds_or_path, ReviewedDataset):
            ds = ds_or_path
            if (ds.tenant_id, ds.agent_id) != (tenant_id, agent_id):
                from .reviewed_import import CrossTenantDatasetError
                raise CrossTenantDatasetError(
                    f"ReviewedDataset scope ({ds.tenant_id!r}, {ds.agent_id!r}) violates ({tenant_id!r}, {agent_id!r})"
                )
            if effective_cutoff:
                cut_dt = parse_aware_iso(effective_cutoff, field_name="cutoff_at")
                if ds.cutoff_at and parse_aware_iso(ds.cutoff_at, field_name="cutoff_at") != cut_dt:
                    from .reviewed_import import DatasetIntegrityError
                    raise DatasetIntegrityError("ReviewedDataset cutoff_at does not match requested cutoff_at")
        elif ds_or_path is not None:
            ds = load_reviewed_dataset(
                ds_or_path,
                tenant_id=tenant_id,
                agent_id=agent_id,
                cutoff_at=effective_cutoff,
            )
        else:
            ds = backend._resolve_dataset(tenant_id, agent_id)

        for row in (*ds.accepted, *ds.excluded_ambiguous):
            assert_not_card_v1(row.metadata, context=row.memory_id)

        if backend is None:
            backend = ReviewedSourceBackend(ds, forgetting_store=self.ctx.forgetting)
        elif not isinstance(backend, ReviewedSourceBackend):
            raise CardV1SourceForbiddenError(
                f"Source backend {type(backend).__name__} is forbidden for reviewed_chat migrations"
            )
        return ds, backend

    def _read_source(self, tenant_id: str, agent_id: str, actor: Actor, at_iso: str, *, exclude_pending: bool = True,
                     reviewed: bool = False, reviewed_backend: Any = None):
        """Source memories as they are now. For reviewed_chat migrations, reads ONLY ReviewedSourceBackend
        (never Card V1 / companion_memory_facts)."""
        from .source_reader import DefaultCompanionSourceBackend, ReviewedSourceBackend, read_source_snapshot
        if reviewed or self.ctx.forbid_card_v1_import or self.ctx.source_kind == REVIEWED_SOURCE_KIND:
            if reviewed_backend is None:
                _, reviewed_backend = self._reviewed_backend_for(tenant_id, agent_id)
            snapshot = read_source_snapshot(reviewed_backend, tenant_id, agent_id, REVIEWED_SOURCE_KIND,
                                            actor=actor, at_iso=at_iso)
        else:
            if isinstance(self.ctx.migration.source_backend, ReviewedSourceBackend):
                raise CardV1SourceForbiddenError(
                    "ReviewedSourceBackend cannot be read with source_engine='card'"
                )
            snapshot = read_source_snapshot(self.ctx.migration.source_backend, tenant_id, agent_id, "card",
                                            actor=actor, at_iso=at_iso)
        if not exclude_pending:
            return snapshot
        pending = self._pending_people({r.client_id for r in snapshot.records},
                                       snapshot.source_metadata.get("forget_pending_clients") or ())
        if not pending:
            return snapshot
        return dataclasses.replace(snapshot, excluded_clients=frozenset(set(snapshot.excluded_clients) | pending))

    @staticmethod
    def _pending_people(people: set[str], forget_pending: Sequence[str]) -> set[str]:
        return {p for p in people if p and p in set(forget_pending)}

    def _may_store(self, tenant_id: str, agent_id: str, forget_pending: Sequence[str],
                   since_iso: str | None = None) -> Callable[[str], bool]:
        """Asked again right before each paid embedding: a forget request pending, or a "forget me" since
        `since_iso` (the run's start), stops that person."""
        pending = frozenset(forget_pending)
        return lambda cid: not (self._pending_people({cid}, pending)
                                or (since_iso is not None and self._erased_since(tenant_id, cid, since_iso)))

    def _erased_since(self, tenant_id: str, person: str, since_iso: str) -> bool:
        """This person asked to be forgotten at or after `since_iso` (Release B's erase marker)."""
        if self.ctx.forgetting is None:
            return False
        return any(m.action_kind == "erase_all" and str(m.cutoff_at) >= since_iso
                   for m in self.ctx.forgetting.list_markers(tenant_id, person))

    def _purge_erased(self, importer: Any, migration_id: str, tenant_id: str, agent_id: str, people: set[str],
                      since_iso: str) -> int:
        """After a copy step: everyone forgotten since the run began loses every copy, including one whose
        write landed after the forget had already wiped Mem0. Their copies are never made again."""
        removed = 0
        for cid in sorted(p for p in people if p and self._erased_since(tenant_id, p, since_iso)):
            removed += int(self.ctx.engine.forget_all(Owner(tenant_id, agent_id, cid)) or 0)
            importer.checkpoint.add_excluded_client(migration_id, cid, "forgotten_during_migration")
        return removed

    @contextlib.contextmanager
    def _agent_lock(self, tenant_id: str, agent_id: str):
        """One migration step per agent at a time, across threads and processes (run, catch-up, rollback
        and start-up recovery). A second step is refused at once, never queued behind the first."""
        tag = hashlib.sha256(f"{tenant_id}/{agent_id}".encode()).hexdigest()[:16]
        if self.ctx.migration.target is not None:     # Postgres: a session advisory lock, across servers
            from ._pgstore import PgConnection
            try:
                with PgConnection(self.ctx.migration.target, "agent").session_lock(f"agent-{tag}"):
                    yield
            except BlockingIOError:
                raise MigrationBusyError("Another migration step for this agent is running") from None
            return
        path = f"{self.ctx.migration.path}.agent-{tag}.lock"
        fh = open(path, "a+")
        try:
            try:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except ImportError:            # Windows dev machine: one process, so a thread lock is enough
                lock = _WIN_LOCKS.setdefault(path, threading.Lock())
                if not lock.acquire(blocking=False):
                    raise MigrationBusyError("Another migration step for this agent is running")
                try:
                    yield
                finally:
                    lock.release()
                return
            except BlockingIOError:
                raise MigrationBusyError("Another migration step for this agent is running") from None
            yield
        finally:
            fh.close()                     # closing the file releases the lock

    def _agent_migrations(self, tenant_id: str, agent_id: str) -> list[dict[str, Any]]:
        mig = self.ctx.migration
        with mig._lock:
            rows = mig._conn.execute("SELECT migration_id, status, updated_at FROM migrations WHERE tenant_id = ? "
                                     "AND agent_id = ? ORDER BY updated_at DESC", (tenant_id, agent_id)).fetchall()
        return [dict(r) for r in rows]

    def _mem0_side(self, tenant_id: str, agent_id: str) -> dict[str, Any] | None:
        """The migration of this agent that is (or may be) serving chat from Mem0, if any."""
        return next((r for r in self._agent_migrations(tenant_id, agent_id) if r["status"] in MEM0_SIDE_STATES), None)

    def _set_status(self, migration_id: str, status: str, tenant_id: str, agent_id: str, actor: Actor,
                    details: dict[str, Any]) -> None:
        mig = self.ctx.migration
        with mig._tx() as conn:
            conn.execute("UPDATE migrations SET status = ?, updated_at = ? WHERE migration_id = ?",
                         (status, now_iso(), migration_id))
            mig._record_event(conn, migration_id=migration_id, tenant_id=tenant_id, agent_id=agent_id,
                              actor_id=actor.user_id, event_type=f"migration.live_{status}", details=details)

    def _people_of_agent(self, tenant_id: str, agent_id: str, importer: Any, snapshot: Any = None) -> set[str]:
        """Everyone whose memory Mem0 may hold for this agent."""
        people: set[str] = set()
        if self.ctx.card_v1 is not None:
            people |= set(self.ctx.card_v1.people(tenant_id, agent_id))
        if snapshot is not None:
            people |= {r.client_id for r in snapshot.records if r.client_id}
        for m in self._agent_migrations(tenant_id, agent_id):
            people |= {str(r.get("client_id") or "") for r in importer.checkpoint.all_records(m["migration_id"])}
        if self.ctx.jobs is not None:
            people |= set(self.ctx.jobs.people(tenant_id, agent_id, self.ctx.target_engine_id))
        return {p for p in people if p}

    def _leftover_records(self, importer: Any, migration_id: str, tenant_id: str, agent_id: str,
                          people: set[str]) -> dict[str, list[str]]:
        """Mem0 records of this agent that this migration did not copy: what an earlier, rolled-back
        migration left (already written back to Card V1, so Card V1 is the truth again)."""
        mine = set(importer.checkpoint.id_map(migration_id, active_only=False).values())
        out: dict[str, list[str]] = {}
        for cid in sorted(people):
            ids = [v.record_id for v in self.ctx.engine.list_records(Owner(tenant_id, agent_id, cid))
                   if v.record_id not in mine]
            if ids:
                out[cid] = ids
        return out

    def preflight(self, tenant_id: str, agent_id: str, companion: dict | None, *, legacy_reply_model: str | None,
                  staged_required: bool, writer_model_id: str | None = None,
                  snapshot: Any = None, at_iso: str | None = None,
                  source_kind: str | None = None, forbid_card_v1_import: bool | None = None,
                  cutoff_at: str | None = None) -> dict[str, Any]:
        """Every reason this migration cannot run now, found before anything is spent. [] = ready."""
        from ..agent_config import EffectiveConfig  # noqa: F401  (import check only)
        from .live_importer import build_dry_run_preview
        ctx, reasons, facts = self.ctx, [], {}
        is_reviewed = self._is_reviewed_mode(
            source_kind=source_kind,
            forbid_card_v1_import=forbid_card_v1_import,
            cutoff_at=cutoff_at,
        )
        if not companion:
            return {"ready": False, "reasons": ["agent_not_found"], "facts": facts}
        comp_engine = companion.get("memory_engine") or "card"
        if is_reviewed:
            if comp_engine not in ("card", REVIEWED_SOURCE_KIND):
                reasons.append("source_is_not_supported_for_reviewed_migration")
            try:
                self._reviewed_cutoff(cutoff_at if cutoff_at is not None else ctx.cutoff_at)
            except MigrationPreflightError as exc:
                reasons.extend(exc.reasons)
            if ctx.chat_messages is None and ctx.chat_db is None:
                reasons.append("reviewed_chat_source_missing")
        elif comp_engine != "card":
            reasons.append("source_is_not_card_v1")
        if ctx.card_v1 is not None:
            try:   # Mem0 keeps each character's memory apart; a shared business memory would vanish from chat
                if ctx.card_v1.memory_scope(tenant_id) == "business":
                    reasons.append("memory_scope_business_not_supported")
            except Exception:
                reasons.append("memory_scope_unreadable")
        if ctx.service is None or ctx.jobs is None:   # Mem0 must take over the turns Card V1 had not learned
            reasons.append("memory_queue_missing")
        if ctx.forgetting is None:
            reasons.append("forgetting_store_missing")
        policy = ctx.config_store.get_policy_internal(tenant_id)
        if policy is None:
            reasons.append("client_policy_missing")
        cfg = ctx.config_store.get_agent_config_internal(tenant_id, agent_id)
        if cfg is not None and cfg.engine != "card":
            reasons.append("agent_already_on_release_b")
        elif staged_required and cfg is None:
            reasons.append("destination_settings_not_staged")
        if ctx.pilot is not None and tenant_id not in ctx.pilot:
            reasons.append("client_not_in_release_b_pilot")
        if not callable(getattr(ctx.engine, "import_records", None)):
            reasons.append("engine_cannot_import")
        try:
            reservation_bound_pico(catalog.FIXED_EMBEDDING_MODEL, role="embedding", input_text="x", max_output_tokens=0)
        except ProviderCallBlocked:
            reasons.append("embedding_price_missing")
        key = _snapshot_key()
        if not key:
            reasons.append("snapshot_key_missing")
        else:
            try:
                from cryptography.fernet import Fernet
                Fernet(key.encode())
            except Exception:
                reasons.append("snapshot_key_invalid")
        if policy is not None:
            if ctx.target_engine_id not in policy.allowed_engines:
                reasons.append("target_engine_not_allowed")
            model = legacy_reply_model or ""
            facts["reply_model_id"] = model
            try:
                entry = catalog.get_model(model)
                if not entry.can_reply:
                    reasons.append(f"reply_model_cannot_reply:{model}")
                if entry.verification_status == "blocked":
                    reasons.append(f"reply_model_blocked:{model}")
                try:   # Release B refuses any reply it cannot price; without a price every chat would fail
                    reservation_bound_pico(model, role="reply", input_text="x", max_output_tokens=1)
                except ProviderCallBlocked:
                    reasons.append(f"reply_price_missing:{model}")
            except Exception:
                reasons.append(f"reply_model_not_in_catalogue:{model}")
            if model and model not in policy.allowed_reply_models:
                reasons.append(f"reply_model_not_allowed_by_policy:{model}")
            writer_to_check = writer_model_id if writer_model_id is not None else (cfg.writer_model_id if cfg is not None else None)
            if writer_to_check is not None or cfg is not None or staged_required:
                w_id = writer_to_check or ""
                facts["writer_model_id"] = w_id
                if cfg is not None and writer_model_id is None and cfg.writer_mode != "single":
                    reasons.append("writer_model_not_chosen")
                elif not w_id:
                    reasons.append("writer_model_not_chosen")
                else:
                    try:
                        w_entry = catalog.get_model(w_id)
                        if not w_entry.can_write:
                            reasons.append(f"writer_model_cannot_write:{w_id}")
                        if w_entry.verification_status == "blocked":
                            reasons.append(f"writer_model_blocked:{w_id}")
                        try:
                            reservation_bound_pico(w_id, role="writer", input_text="x", max_output_tokens=1)
                        except ProviderCallBlocked:
                            reasons.append(f"writer_price_missing:{w_id}")
                    except Exception:
                        reasons.append(f"writer_model_not_in_catalogue:{w_id}")
                    if w_id not in policy.allowed_writer_models:
                        reasons.append(f"writer_model_not_allowed_by_policy:{w_id}")
            else:
                w_id = ""
            if ctx.ledger is not None:
                try:
                    ensure_budget(ctx.ledger, policy)
                except Exception as exc:
                    reasons.append(f"budget_not_configured:{type(exc).__name__}")
                held = len(ctx.ledger.list_unresolved(tenant_id)) if hasattr(ctx.ledger, "list_unresolved") else 0
                if held:   # every paid call of this client is stopped until an admin settles them
                    reasons.append(f"held_charges_unresolved:{held}")
                if callable(getattr(ctx.ledger, "is_halted", None)) and ctx.ledger.is_halted(tenant_id):
                    reasons.append("client_spending_halted")
            for role, mid in (("embedding", catalog.FIXED_EMBEDDING_MODEL), ("reply", model), ("writer", w_id)):
                if role == "reply" and any(r.startswith("reply_model_not_in") for r in reasons):
                    continue
                if role == "writer" and (not mid or any(r.startswith("writer_model_not_in") for r in reasons)):
                    continue
                problem = _reply_route_check(ctx.gateway, policy, mid, role)
                if problem:
                    reasons.append(problem)
        if snapshot is not None:
            preview = build_dry_run_preview(snapshot, at_iso=at_iso or now_iso())
            people = sorted({r.client_id for r in snapshot.records if r.record_id in set(preview.eligible_ids)})
            excluded = self._pending_people(set(people), snapshot.source_metadata.get("forget_pending_clients") or ())
            facts.update(eligible_records=len(preview.eligible_ids), people=len(people),
                         people_excluded_forget_pending=len(excluded),
                         records_excluded_forget_pending=sum(1 for r in snapshot.records
                                                             if r.client_id in excluded
                                                             and r.record_id in set(preview.eligible_ids)))
        return {"ready": not reasons, "reasons": reasons, "facts": facts}

    # prepare / approve ------------------------------------------------------------------------------

    def prepare_reviewed(
        self,
        tenant_id: str,
        agent_id: str,
        companion: dict | None,
        *,
        legacy_reply_model: str | None,
        writer_model_id: str,
        actor: Actor,
        reviewed_dataset: Any = None,
        cutoff_at: str | None = None,
        source_kind: str = REVIEWED_SOURCE_KIND,
        forbid_card_v1_import: bool = True,
        at_iso: str | None = None,
    ) -> dict[str, Any]:
        """Prepare a reviewed-chat migration (never reads or copies Card V1 / companion_memory_facts)."""
        return self.prepare(
            tenant_id,
            agent_id,
            companion,
            legacy_reply_model=legacy_reply_model,
            writer_model_id=writer_model_id,
            actor=actor,
            at_iso=at_iso,
            source_kind=source_kind,
            forbid_card_v1_import=forbid_card_v1_import,
            reviewed_dataset=reviewed_dataset,
            cutoff_at=cutoff_at,
        )

    def prepare(self, tenant_id: str, agent_id: str, companion: dict | None, *, legacy_reply_model: str | None,
                writer_model_id: str, actor: Actor, at_iso: str | None = None,
                source_kind: str | None = None, forbid_card_v1_import: bool | None = None,
                reviewed_dataset: Any = None, cutoff_at: str | None = None) -> dict[str, Any]:
        """Preflight, stage the destination settings (still serving Card V1) with the memory writer the admin
        picked, and record the plan."""
        import json
        import uuid
        from .live_importer import build_dry_run_preview
        from .planner import MigrationPlanRequest
        if not actor.is_admin():
            raise PermissionDeniedError("Only an Anril admin may prepare a migration")
        is_reviewed = self._is_reviewed_mode(
            source_kind=source_kind,
            forbid_card_v1_import=forbid_card_v1_import,
            reviewed_dataset=reviewed_dataset,
            cutoff_at=cutoff_at,
        )
        at = at_iso or now_iso()
        cs = self.ctx.config_store
        memory_enabled = int((companion or {}).get("memory_level") or 1) >= 2
        reviewed_ds = None
        reviewed_backend = None
        if is_reviewed:
            reviewed_ds, reviewed_backend = self._reviewed_backend_for(
                tenant_id,
                agent_id,
                reviewed_dataset=reviewed_dataset,
                cutoff_at=cutoff_at,
            )
            requested_cutoff = cutoff_at if cutoff_at is not None else self.ctx.cutoff_at
            cutoff_at = self._reviewed_cutoff(
                requested_cutoff if requested_cutoff is not None else reviewed_ds.cutoff_at
            )
        if cs.get_policy_internal(tenant_id) is not None and companion is not None:
            cs.stage_migration_destination(
                tenant_id, agent_id, actor, writer_model_id=writer_model_id,
                reply_model_id=str(legacy_reply_model), memory_enabled=memory_enabled,
                target_engine=self.ctx.target_engine_id, language=companion.get("language"),
                dry_run=True)
        raw_snap = self._read_source(tenant_id, agent_id, actor, at, exclude_pending=False,
                                     reviewed=is_reviewed, reviewed_backend=reviewed_backend)
        pf = self.preflight(tenant_id, agent_id, companion, legacy_reply_model=legacy_reply_model,
                            staged_required=False, writer_model_id=writer_model_id, at_iso=at,
                            snapshot=raw_snap, source_kind=REVIEWED_SOURCE_KIND if is_reviewed else source_kind,
                            forbid_card_v1_import=True if is_reviewed else forbid_card_v1_import,
                            cutoff_at=cutoff_at)
        snapshot = self._read_source(tenant_id, agent_id, actor, at,
                                     reviewed=is_reviewed, reviewed_backend=reviewed_backend)
        if not pf["ready"]:
            raise MigrationPreflightError(pf["reasons"])
        staged = cs.stage_migration_destination(
            tenant_id, agent_id, actor, writer_model_id=writer_model_id, reply_model_id=str(legacy_reply_model),
            memory_enabled=memory_enabled,
            target_engine=self.ctx.target_engine_id, language=(companion or {}).get("language"))
        policy = cs.get_policy_internal(tenant_id)
        plan = self.ctx.migration.preview(
            MigrationPlanRequest(
                migration_id=f"mig-{uuid.uuid4().hex[:12]}", tenant_id=tenant_id, agent_id=agent_id,
                source_engine="card", target_engine=self.ctx.target_engine_id, target_tenant_id=tenant_id,
                target_agent_id=agent_id, policy=policy,
                embedding_route=policy.provider_routes.get("embedding", catalog.FIXED_EMBEDDING_DEFAULT_ROUTE),
                now_iso=at),
            actor=actor,
            source_backend=_ReviewedPreviewBackend(reviewed_backend) if is_reviewed else None,
            config_store=cs)
        eff_cutoff = cutoff_at
        if is_reviewed:
            mig = self.ctx.migration
            row = mig._load_migration_row(plan.migration_id)
            plan_payload = json.loads(row["plan_json"])
            plan_payload.update({
                "migration_origin": REVIEWED_SOURCE_KIND,
                "source_kind": REVIEWED_SOURCE_KIND,
                "forbid_card_v1_import": True,
                "cutoff_at": eff_cutoff,
                "dataset_sha256": reviewed_ds.sha256 if reviewed_ds else None,
                "excluded_ambiguous_count": len(reviewed_ds.excluded_ambiguous) if reviewed_ds else 0,
            })
            src_ns = f"reviewed_chat_{tenant_id}_{agent_id}"
            with mig._tx() as conn:
                conn.execute(
                    "UPDATE migrations SET source_namespace = ?, plan_json = ?, updated_at = ? WHERE migration_id = ?",
                    (src_ns, json.dumps(plan_payload), now_iso(), plan.migration_id),
                )
                mig._record_event(
                    conn,
                    migration_id=plan.migration_id,
                    tenant_id=tenant_id,
                    agent_id=agent_id,
                    actor_id=actor.user_id,
                    event_type="migration.reviewed_prepared",
                    details={
                        "migration_origin": REVIEWED_SOURCE_KIND,
                        "source_kind": REVIEWED_SOURCE_KIND,
                        "forbid_card_v1_import": True,
                        "cutoff_at": eff_cutoff,
                        "dataset_sha256": reviewed_ds.sha256 if reviewed_ds else None,
                    },
                )
        preview = build_dry_run_preview(snapshot, at_iso=at)
        res = {
            "migration_id": plan.migration_id, "fingerprint": self.ctx.migration.plan_fingerprint(plan.migration_id),
            "blocked": plan.blocked, "block_reasons": list(plan.block_reasons),
            "import_embedding_calls": len(preview.eligible_ids), "inventory": preview.counts,
            "preflight": pf["facts"],
            "staged_settings": {"engine": staged.engine, "reply_model_id": staged.reply_model_id,
                                "writer_model_id": staged.writer_model_id,
                                "memory_enabled": staged.memory_enabled, "config_version": staged.config_version},
            "serving_engine": "card",
        }
        if is_reviewed:
            res.update({
                "migration_origin": REVIEWED_SOURCE_KIND,
                "source_kind": REVIEWED_SOURCE_KIND,
                "forbid_card_v1_import": True,
                "cutoff_at": eff_cutoff,
                "dataset_sha256": reviewed_ds.sha256 if reviewed_ds else None,
                "excluded_ambiguous_count": len(reviewed_ds.excluded_ambiguous) if reviewed_ds else 0,
            })
        return res

    def _approved_config_for(self, migration_id: str, approval_id: str,
                             plan_dict: dict[str, Any] | None = None) -> dict[str, Any] | None:
        import json
        mig = self.ctx.migration
        with mig._lock:
            rows = mig._conn.execute(
                "SELECT details_json FROM migration_events WHERE migration_id = ? AND event_type = ? "
                "ORDER BY id DESC",
                (migration_id, "migration.live_approval_config"),
            ).fetchall()
        for r in rows:
            details = json.loads(r["details_json"])
            if details.get("approval_id") == approval_id:
                return details.get("staged_settings")
        if plan_dict is not None:
            return plan_dict.get("staged_settings")
        return None

    def _require_unchanged_staged_config(self, tenant_id: str, agent_id: str,
                                         expected: dict[str, Any] | None) -> None:
        from .service import MigrationApprovalError
        if expected is None:
            return
        current = _config_snapshot(self.ctx.config_store.get_agent_config_internal(tenant_id, agent_id))
        if current is None:
            raise MigrationApprovalError(
                "Character destination settings are missing; re-prepare and re-approve the migration",
                reason="staged_config_changed",
            )
        for field_name in ("config_version", "writer_model_id", "reply_model_id", "memory_enabled"):
            if field_name in expected and current.get(field_name) != expected[field_name]:
                raise MigrationApprovalError(
                    f"Selected character settings changed ({field_name}) since approval; "
                    "re-prepare and re-approve the migration",
                    reason="staged_config_changed",
                )

    def approve(self, migration_id: str, tenant_id: str, agent_id: str, *, actor: Actor, fingerprint: str,
                probes: Sequence[Any], ttl_seconds: int = 900, delta_allowance: int | None = None,
                at_iso: str | None = None, companion: dict | None = None,
                legacy_reply_model: str | None = None) -> dict[str, Any]:
        """The admin approves the exact plan, the probes and one cap over every paid embedding. The same
        preflight as the run is checked first, so an approval is never issued for a run that would refuse."""
        import json
        import math
        from .live_importer import build_dry_run_preview
        from .service import MigrationApprovalError
        mig = self.ctx.migration
        row = mig._load_migration_row(migration_id)
        if (row["tenant_id"], row["agent_id"]) != (tenant_id, agent_id):
            from .service import MigrationNotFoundError
            raise MigrationNotFoundError(migration_id)
        if not probes:
            raise MigrationPreflightError(["retrieval_probes_missing"])
        self._require_runnable(row, tenant_id, agent_id)
        plan_dict = json.loads(row["plan_json"])
        plan_staged = plan_dict.get("staged_settings")
        current_cfg = self.ctx.config_store.get_agent_config_internal(tenant_id, agent_id)
        current_snap = _config_snapshot(current_cfg)
        if plan_staged is not None:
            if current_snap is None:
                raise MigrationApprovalError(
                    "Character destination settings are missing; prepare the migration again",
                    reason="staged_config_changed",
                )
            for field_name in ("writer_model_id", "reply_model_id", "memory_enabled"):
                if current_snap.get(field_name) != plan_staged.get(field_name):
                    raise MigrationApprovalError(
                        f"Selected character settings changed ({field_name}) since prepare; "
                        "prepare the migration again",
                        reason="staged_config_changed",
                    )
            if row["status"] == "previewed" and current_snap.get("config_version") != plan_staged.get("config_version"):
                raise MigrationApprovalError(
                    "Selected character settings changed (config_version) since prepare; "
                    "prepare the migration again",
                    reason="staged_config_changed",
                )
        is_reviewed = self._is_reviewed_mode(plan_dict=plan_dict, row=row)
        reviewed_backend = None
        if is_reviewed:
            cutoff_at = self._reviewed_cutoff(plan_dict.get("cutoff_at"))
            _, reviewed_backend = self._reviewed_backend_for(tenant_id, agent_id, cutoff_at=cutoff_at)
        at = at_iso or now_iso()
        if companion is not None:
            pf = self.preflight(tenant_id, agent_id, companion, legacy_reply_model=legacy_reply_model,
                                staged_required=True,
                                snapshot=self._read_source(tenant_id, agent_id, actor, at, exclude_pending=False,
                                                           reviewed=is_reviewed, reviewed_backend=reviewed_backend),
                                at_iso=at,
                                source_kind=REVIEWED_SOURCE_KIND if is_reviewed else None,
                                forbid_card_v1_import=True if is_reviewed else None,
                                cutoff_at=plan_dict.get("cutoff_at"))
            if pf["reasons"]:
                raise MigrationPreflightError(pf["reasons"])
        snapshot = self._read_source(tenant_id, agent_id, actor, at,
                                     reviewed=is_reviewed, reviewed_backend=reviewed_backend)
        import_calls = len(build_dry_run_preview(snapshot, at_iso=at).eligible_ids)
        verification_calls = len(probes) * VERIFY_EMBEDS_PER_PROBE
        allowance = int(delta_allowance) if delta_allowance is not None else max(20, math.ceil(import_calls * 0.1))
        probes_json = json.dumps([dataclasses.asdict(p) if dataclasses.is_dataclass(p) else dict(p) for p in probes],
                                 sort_keys=True, default=list)
        approval = mig.issue_approval(migration_id, actor=actor, expected_fingerprint=fingerprint,
                                      ttl_seconds=ttl_seconds, probes_json=probes_json, import_calls=import_calls,
                                      verification_calls=verification_calls, delta_allowance=allowance)
        with mig._tx() as conn:
            mig._record_event(
                conn,
                migration_id=migration_id,
                tenant_id=tenant_id,
                agent_id=agent_id,
                actor_id=actor.user_id,
                event_type="migration.live_approval_config",
                details={"approval_id": approval["approval_id"], "staged_settings": current_snap},
            )
        total = import_calls + verification_calls + allowance
        approval.update(max_paid_embedding_calls_total=total, import_calls=import_calls,
                        verification_calls=verification_calls, delta_allowance=allowance)
        approval.pop("probes_json", None)
        return approval

    # execute ------------------------------------------------------------------------------------------

    def _require_runnable(self, row: Any, tenant_id: str, agent_id: str) -> None:
        if row["status"] not in RUNNABLE_STATES:
            raise MigrationStateError("migration_not_runnable",
                                      f"This migration is {row['status']}; it cannot be run again")
        other = self._mem0_side(tenant_id, agent_id)
        if other is not None and other["migration_id"] != row["migration_id"]:
            raise MigrationStateError("another_migration_active",
                                      f"Migration {other['migration_id']} of this agent is {other['status']}")

    def _approval_row(self, approval_id: str) -> dict[str, Any] | None:
        mig = self.ctx.migration
        with mig._lock:
            r = mig._conn.execute("SELECT * FROM migration_run_approvals WHERE approval_id = ?",
                                  (approval_id,)).fetchone()
        return dict(r) if r else None

    def _negative_owners(self, tenant_id: str, agent_id: str, probes: Sequence[Any]) -> list[Owner]:
        """For each probed person: the same question asked as a person with no memories, as another agent
        of this client, and as another client. None may see a copied record. (Real people of this agent are
        checked against each other by the probes' wrong-person and cross-person checks.)"""
        owners: list[Owner] = []
        for cid in sorted({p.client_id for p in probes}):
            owners += [Owner(tenant_id, agent_id, f"negative-control-person-of-{cid}"),
                       Owner(tenant_id, f"negative-control-agent-{agent_id}", cid),
                       Owner(f"negative-control-client-{tenant_id}", agent_id, cid)]
        return owners

    def _durable_reread(self, importer: Any, migration_id: str, tenant_id: str, agent_id: str) -> bool:
        """The copy as a restarted process would see it: a freshly opened checkpoint agrees with this run,
        and every copied record is listed by the engine under its person."""
        from .live_importer import ImportCheckpointStore
        fresh = ImportCheckpointStore(self.ctx.migration.sibling_path("live_import"))
        try:
            fresh_map = fresh.id_map(migration_id)
            rows = fresh.all_records(migration_id)
        finally:
            fresh.close()
        if fresh_map != importer.checkpoint.id_map(migration_id):
            return False
        wanted: dict[str, set[str]] = {}
        for r in rows:
            if r.get("target_mem0_id") and str(r["source_record_id"]) in fresh_map:
                wanted.setdefault(str(r.get("client_id") or ""), set()).add(str(r["target_mem0_id"]))
        for cid, ids in wanted.items():
            listed = {v.record_id for v in self.ctx.engine.list_records(Owner(tenant_id, agent_id, cid))}
            if not ids <= listed:
                return False
        return True

    def _prove_switch(self, tenant_id: str, agent_id: str, companion: dict) -> dict[str, Any]:
        """The chat's own resolver must now pick the target engine, and so must a freshly opened settings
        store (what a restarted server reads)."""
        target = self.ctx.target_engine_id
        fresh_engine = None
        reopen = self.ctx.config_target if self.ctx.config_target is not None else self.ctx.config_db_path
        if reopen:
            fresh = AgentConfigStore(reopen)
            cfg = fresh.get_agent_config_internal(tenant_id, agent_id)
            fresh_engine = cfg.engine if cfg else None
            close = getattr(fresh, "close", None)
            if callable(close):
                close()
        resolved = self.ctx.runtime_check(tenant_id, companion) or {}
        ok = (resolved.get("engine") == target and resolved.get("mode") == "release_b"
              and (not reopen or fresh_engine == target))
        return {"ok": ok, "resolver": resolved, "fresh_settings_engine": fresh_engine}

    def _catch_up(self, importer: Any, tenant_id: str, agent_id: str, actor: Actor, migration_id: str,
                  calls_factory: Callable, at_iso: str, *, may_store: Callable[[str], bool] | None = None,
                  since_iso: str | None = None) -> tuple[Any, dict[str, Any]]:
        snapshot = self._read_source(tenant_id, agent_id, actor, at_iso)
        since = since_iso or at_iso
        if may_store is None:
            may_store = self._may_store(tenant_id, agent_id,
                                        snapshot.source_metadata.get("forget_pending_clients") or (), since)
        events = build_catch_up_events(importer.checkpoint.all_records(migration_id), snapshot,
                                       tombstones=importer.checkpoint.list_tombstones(migration_id), at_iso=at_iso,
                                       removals=importer.checkpoint.removal_counts(migration_id))
        if not events:
            self._purge_erased(importer, migration_id, tenant_id, agent_id,
                               self._people_of_agent(tenant_id, agent_id, importer, snapshot), since)
            return snapshot, {"events": 0, "applied": 0, "deleted": 0, "failed": {}}
        applied, deleted, _embeds, llms, failed = importer.reconcile_deltas(
            tenant_id=tenant_id, agent_id=agent_id, source_engine="card", migration_id=migration_id,
            delta_events=events, calls_factory=calls_factory, may_store=may_store)
        self._purge_erased(importer, migration_id, tenant_id, agent_id,
                           self._people_of_agent(tenant_id, agent_id, importer, snapshot), since)
        if llms:
            failed = {**failed, "_llm": f"{llms} writer calls during catch-up"}
        return snapshot, {"events": len(events), "applied": len(applied), "deleted": len(deleted),
                          "failed": dict(failed)}

    def _journal(self, migration_id: str, status: str, payload: dict[str, Any], event: str, actor: Actor,
                 tenant_id: str, agent_id: str) -> None:
        import json
        mig = self.ctx.migration
        with mig._tx() as conn:
            conn.execute("UPDATE migrations SET status = ?, copy_summary_json = ?, updated_at = ? WHERE migration_id = ?",
                         (status, json.dumps(payload, default=str), now_iso(), migration_id))
            mig._record_event(conn, migration_id=migration_id, tenant_id=tenant_id, agent_id=agent_id,
                              actor_id=actor.user_id, event_type=event, details=payload)

    def execute(self, migration_id: str, tenant_id: str, agent_id: str, companion: dict | None, *,
                legacy_reply_model: str | None, approval_id: str, actor: Actor,
                at: datetime | None = None) -> dict[str, Any]:
        import json
        from .verifier import RetrievalProbe
        from .service import MigrationApprovalError, MigrationNotFoundError
        if not actor.is_admin():
            raise PermissionDeniedError("Only an Anril admin may run a migration")
        with self._agent_lock(tenant_id, agent_id):
            return self._execute_locked(migration_id, tenant_id, agent_id, companion,
                                        legacy_reply_model=legacy_reply_model, approval_id=approval_id,
                                        actor=actor, at=at)

    def _execute_locked(self, migration_id: str, tenant_id: str, agent_id: str, companion: dict | None, *,
                        legacy_reply_model: str | None, approval_id: str, actor: Actor,
                        at: datetime | None) -> dict[str, Any]:
        import json
        from .live_importer import build_recovery_snapshot, export_recovery_snapshot
        from .verifier import RetrievalProbe
        from .service import MigrationApprovalError, MigrationNotFoundError
        mig, ctx = self.ctx.migration, self.ctx
        row = mig._load_migration_row(migration_id)
        if (row["tenant_id"], row["agent_id"]) != (tenant_id, agent_id):
            raise MigrationNotFoundError(migration_id)
        self._require_runnable(row, tenant_id, agent_id)
        when = (at or datetime.now(timezone.utc)).astimezone(timezone.utc)
        at_iso = when.isoformat()
        appr = self._approval_row(approval_id)
        plan_dict = json.loads(row["plan_json"])
        is_reviewed = self._is_reviewed_mode(plan_dict=plan_dict, row=row)
        reviewed_ds = None
        reviewed_backend = None
        reviewed_cutoff = None
        if is_reviewed:
            reviewed_cutoff = self._reviewed_cutoff(plan_dict.get("cutoff_at"))
            reviewed_ds, reviewed_backend = self._reviewed_backend_for(
                tenant_id, agent_id, cutoff_at=reviewed_cutoff
            )
        expected_cfg = self._approved_config_for(migration_id, approval_id, plan_dict)
        if appr is not None and appr["used_at"] is None and (
            appr["migration_id"], appr["tenant_id"], appr["agent_id"]
        ) == (migration_id, tenant_id, agent_id):
            self._require_unchanged_staged_config(tenant_id, agent_id, expected_cfg)
        probes_raw = json.loads(appr["probes_json"]) if appr and appr.get("probes_json") else []
        raw1 = self._read_source(tenant_id, agent_id, actor, at_iso, exclude_pending=False,
                                 reviewed=is_reviewed, reviewed_backend=reviewed_backend)
        pf = self.preflight(tenant_id, agent_id, companion, legacy_reply_model=legacy_reply_model,
                            staged_required=True, snapshot=raw1, at_iso=at_iso,
                            source_kind=REVIEWED_SOURCE_KIND if is_reviewed else None,
                            forbid_card_v1_import=True if is_reviewed else None,
                            cutoff_at=plan_dict.get("cutoff_at"))
        if appr is not None and not probes_raw:
            pf["reasons"].append("approval_has_no_probes")
        if pf["reasons"]:
            raise MigrationPreflightError(pf["reasons"])       # the approval is still unused
        if is_reviewed:
            try:
                read_catchup_turns(
                    tenant_id=tenant_id, agent_id=agent_id, cutoff_at=reviewed_cutoff,
                    messages=ctx.chat_messages, db=ctx.chat_db,
                )
            except Exception as exc:
                logger.warning("Reviewed migration %s chat source read failed: %s",
                               migration_id, type(exc).__name__)
                raise MigrationPreflightError(["reviewed_chat_source_unreadable"]) from None
        approval = mig._consume_approval(approval_id, migration_id=migration_id, tenant_id=tenant_id,
                                         agent_id=agent_id, actor=actor, now=when)
        probes = [RetrievalProbe(probe_id=p["probe_id"], client_id=p["client_id"], query=p["query"],
                                 expected_record_ids=tuple(p["expected_record_ids"]),
                                 forbidden_record_ids=tuple(p.get("forbidden_record_ids") or ()))
                  for p in probes_raw]
        import_calls = approval["import_calls"] if approval["import_calls"] is not None else approval["max_embedding_calls"]
        meter = MigrationSpendMeter(int(import_calls) + int(approval["verification_calls"] or 0)
                                    + int(approval["delta_allowance"] or 0))
        calls_factory = self._calls_factory(tenant_id, agent_id, meter)
        src_ns = row["source_namespace"] or (
            f"reviewed_chat_{tenant_id}_{agent_id}" if is_reviewed else f"source_card_{tenant_id}_{agent_id}"
        )
        mig.cutover_controller.register_agent(tenant_id=tenant_id, agent_id=agent_id, engine="card", namespace=src_ns)
        in_db = ctx.migration.target is not None      # Postgres: the snapshot is a row, not a file
        snap_dir = None if in_db else ctx.data_dir / "migration-snapshots"
        if snap_dir is not None:
            snap_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        importer = self._importer()
        base = {"approval_id": approval_id, "migration_id": migration_id}
        forget_pending = raw1.source_metadata.get("forget_pending_clients") or ()
        may_store = self._may_store(tenant_id, agent_id, forget_pending, at_iso)
        snapshot1 = self._read_source(tenant_id, agent_id, actor, at_iso,
                                      reviewed=is_reviewed, reviewed_backend=reviewed_backend)
        excluded_people = sorted(set(snapshot1.excluded_clients) - set(raw1.excluded_clients))
        switched = False

        def out(status: str, **extra: Any) -> dict[str, Any]:
            result = {**base, "status": status, "spend": meter.to_dict(),
                      "people_excluded_forget_pending": len(excluded_people), **extra}
            self._journal(migration_id, status, result, f"migration.live_{status}", actor, tenant_id, agent_id)
            return result
        try:
            # What an earlier, rolled-back migration left in Mem0 goes before this copy only for Card V1;
            # reviewed-chat migrations never wipe existing reviewed memories unless explicitly erased.
            if not is_reviewed:
                people = self._people_of_agent(tenant_id, agent_id, importer, snapshot1)
                leftovers = self._leftover_records(importer, migration_id, tenant_id, agent_id, people)
                for cid, ids in leftovers.items():
                    for rid in ids:
                        ctx.engine.forget_one(Owner(tenant_id, agent_id, cid), rid)
            meter.phase = "import"
            if is_reviewed:
                if in_db:
                    data, snap_sha = build_recovery_snapshot(
                        snapshot1, migration_id=migration_id, key=_snapshot_key(),
                        allow_plaintext=False, exported_at=at_iso,
                    )
                    importer.checkpoint.save_snapshot(
                        migration_id, tenant_id, agent_id, data, snap_sha, len(snapshot1.records)
                    )
                else:
                    snap_meta = export_recovery_snapshot(
                        snapshot1, snap_dir / f"{migration_id}.enc", migration_id=migration_id,
                        key=_snapshot_key(), allow_plaintext=False, exported_at=at_iso,
                    )
                    snap_sha = snap_meta["payload_sha256"]
                imp = import_reviewed_memories(
                    reviewed_ds,
                    engine=ctx.engine,
                    migration_id=migration_id,
                    calls_factory=calls_factory,
                    tenant_id=tenant_id,
                    agent_id=agent_id,
                    forgetting_store=ctx.forgetting,
                    checkpoint=importer.checkpoint,
                    register_owner=self._register_owner,
                    may_store=may_store,
                )
            else:
                imp = importer.run_import(snapshot1, migration_id=migration_id, calls_factory=calls_factory,
                                          snapshot_path=None if in_db else snap_dir / f"{migration_id}.enc",
                                          snapshot_in_db=in_db, snapshot_key=_snapshot_key(),
                                          at_iso=at_iso, may_store=may_store)
                snap_sha = imp.snapshot_sha256
            self._purge_erased(importer, migration_id, tenant_id, agent_id,
                               self._people_of_agent(tenant_id, agent_id, importer, snapshot1), at_iso)
            copied = len(imp.imported_now)
            if imp.status != "completed" or imp.llm_calls:
                return out("partial_failure" if imp.status == "completed" else imp.status, copied=copied,
                           failed=imp.failed, llm_calls=imp.llm_calls, serving_engine="card")
            meter.phase = "catch_up_before_switch"
            if is_reviewed:
                snapshot2 = self._read_source(tenant_id, agent_id, actor, at_iso,
                                              reviewed=True, reviewed_backend=reviewed_backend)
                cu1 = {"events": 0, "applied": 0, "deleted": 0, "failed": {}}
            else:
                snapshot2, cu1 = self._catch_up(importer, tenant_id, agent_id, actor, migration_id, calls_factory, at_iso,
                                                may_store=may_store)
            if cu1["failed"]:
                return out("partial_failure", copied=copied, catch_up=cu1, serving_engine="card")
            meter.phase = "verification"
            ver = importer.verify_live_target(snapshot2, migration_id=migration_id, probes=probes,
                                              calls_factory=calls_factory, at_iso=at_iso,
                                              other_scope_owners=self._negative_owners(tenant_id, agent_id, probes))
            with mig._tx() as conn:
                conn.execute("INSERT INTO migration_verifications (migration_id, tenant_id, agent_id, passed, "
                             "report_json, checked_at) VALUES (?, ?, ?, ?, ?, ?)",
                             (migration_id, tenant_id, agent_id, 1 if ver.passed else 0,
                              json.dumps(ver.to_dict()), ver.checked_at))
            if not ver.passed:
                return out("verification_failed", copied=copied, catch_up=cu1,
                           failure_reasons=list(ver.failure_reasons), serving_engine="card")
            restart_ok = self._durable_reread(importer, migration_id, tenant_id, agent_id)
            if not restart_ok:
                return out("verification_failed", copied=copied, failure_reasons=["durable_reread_failed"],
                           serving_engine="card")
            meter.phase = "switch"
            self._require_unchanged_staged_config(tenant_id, agent_id, expected_cfg)
            # Durable before the engine flips: a crash or error from here on is undone (here, or by the
            # start-up recovery) before Mem0 is trusted to serve this agent.
            self._set_status(migration_id, "switching", tenant_id, agent_id, actor,
                             {"approval_id": approval_id,
                              **({"migration_origin": REVIEWED_SOURCE_KIND} if is_reviewed else {})})
            switched = True
            cut = importer.cutover_after_verify(verification=ver, actor=actor, target_engine_id=ctx.target_engine_id,
                                                source_namespace=src_ns, approval_notes=f"approval:{approval_id}",
                                                config_store=ctx.config_store, cutover_at=at_iso,
                                                restart_verified=restart_ok)
            if is_reviewed:
                handed = 0
                meter.phase = "catch_up_after_switch"
                cu2 = self._run_reviewed_catchup(
                    importer, migration_id, tenant_id, agent_id, cutoff_at=reviewed_cutoff
                )
            else:
                # Chat Card V1 had not learned yet (it learns in batches) is Mem0's to learn from now on.
                everyone = self._people_of_agent(tenant_id, agent_id, importer, snapshot1)
                waiting = set(forget_pending) & everyone                                    # a forget request pending
                handed = self._hand_over_unlearned(tenant_id, agent_id, approval_id, everyone - waiting,
                                                   since_iso=at_iso, defer=waiting)
                meter.phase = "catch_up_after_switch"
                _snap3, cu2 = self._catch_up(importer, tenant_id, agent_id, actor, migration_id, calls_factory, at_iso,
                                             may_store=may_store)
            proof = self._prove_switch(tenant_id, agent_id, companion or {"id": agent_id})
            if not proof["ok"] or cu2["failed"]:
                undone = self._rollback(importer, migration_id, tenant_id, agent_id, actor, at_iso,
                                        is_reviewed=is_reviewed, switch_serving_config=True)
                return out("switch_not_proven_rolled_back", copied=copied, proof=proof, catch_up_after=cu2,
                           rollback=undone, serving_engine="card")
            with mig._tx() as conn:
                conn.execute("UPDATE migrations SET cutover_json = ? WHERE migration_id = ?",
                             (json.dumps({"applied": cut.applied, "previous_engine": cut.previous_engine,
                                          "active_engine": cut.active_engine, "fencing_epoch": cut.fencing_epoch,
                                          "rollback_until": cut.rollback_until, "approved_by": actor.user_id,
                                          "approved_at": at_iso, "routing_state": cut.routing_state.to_dict(),
                                          **({"migration_origin": REVIEWED_SOURCE_KIND,
                                              "preserve_reviewed_memories": True,
                                              "cutoff_at": reviewed_cutoff}
                                             if is_reviewed else {})}),
                              migration_id))
            return out("cut_over", copied=copied, catch_up_before=cu1, catch_up_after=cu2, proof=proof,
                       turns_handed_to_mem0=handed,
                       active_engine=cut.active_engine, serving_engine=cut.active_engine,
                       fencing_epoch=cut.fencing_epoch, rollback_until=cut.rollback_until,
                       snapshot_sha256=snap_sha, llm_calls=0,
                       **({"migration_origin": REVIEWED_SOURCE_KIND,
                           "source_kind": REVIEWED_SOURCE_KIND,
                           "forbid_card_v1_import": True} if is_reviewed else {}))
        except MigrationApprovalError:
            raise
        except Exception as exc:
            logger.error("migration %s stopped: %s", migration_id, type(exc).__name__)
            error = f"{type(exc).__name__}: {str(exc)[:300]}"
            if not switched:
                return out("failed", error=error, serving_engine="card")
            # The engine may already have flipped and nothing proved it: undo it now. If undoing fails too,
            # the migration stays 'switching' and the next start-up finishes the rollback before any chat.
            try:
                undone = self._rollback(importer, migration_id, tenant_id, agent_id, actor, at_iso,
                                        is_reviewed=is_reviewed, switch_serving_config=True)
            except Exception as exc2:
                logger.error("migration %s: rollback after a failed switch stopped: %s", migration_id,
                             type(exc2).__name__)
                cfg = ctx.config_store.get_agent_config_internal(tenant_id, agent_id)
                return {**base, "status": "switching", "error": error,
                        "rollback_error": f"{type(exc2).__name__}: {str(exc2)[:300]}",
                        "serving_engine": cfg.engine if cfg else "card", "spend": meter.to_dict(),
                        "recovery": "the next start-up or rollback call finishes switching back to Card V1"}
            return out("switch_not_proven_rolled_back", error=error, rollback=undone, serving_engine="card")
        finally:
            try:     # whatever the outcome, nobody forgotten during this run keeps a copy
                self._purge_erased(importer, migration_id, tenant_id, agent_id,
                                   self._people_of_agent(tenant_id, agent_id, importer, snapshot1), at_iso)
            finally:
                importer.close()

    @staticmethod
    def _reviewed_cutoff(cutoff_at: str | None) -> str:
        if cutoff_at is None or cutoff_at == "":
            raise MigrationPreflightError(["reviewed_chat_cutoff_missing"])
        try:
            return parse_aware_iso(cutoff_at, field_name="cutoff_at").astimezone(timezone.utc).isoformat()
        except DatasetIntegrityError:
            raise MigrationPreflightError(["invalid_cutoff_at"]) from None

    def _run_reviewed_catchup(
        self,
        importer: Any,
        migration_id: str,
        tenant_id: str,
        agent_id: str,
        *,
        cutoff_at: str | None,
        messages: Sequence[Mapping[str, Any]] | None = None,
        db: Any = None,
        cursor: Any = None,
    ) -> dict[str, Any]:
        """Run incremental post-cutoff chat catch-up for a reviewed migration without touching Card V1."""
        eff_messages = messages if messages is not None else self.ctx.chat_messages
        eff_db = db if db is not None else self.ctx.chat_db
        cutoff_at = self._reviewed_cutoff(cutoff_at)
        if eff_messages is None and eff_db is None:
            raise MigrationPreflightError(["reviewed_chat_source_missing"])
        eff = None
        if self.ctx.service is not None:
            eff = self.ctx.config_store.resolve_effective(tenant_id, agent_id, budget_ok=True)
        res = run_incremental_catchup(
            tenant_id=tenant_id,
            agent_id=agent_id,
            cutoff_at=cutoff_at,
            migration_id=migration_id,
            messages=eff_messages,
            db=eff_db,
            cursor=cursor,
            forgetting_store=self.ctx.forgetting,
            checkpoint=importer.checkpoint,
            jobs=self.ctx.jobs,
            service=self.ctx.service,
            effective_config=eff,
            engine=None if self.ctx.service is not None else self.ctx.engine,
            register_owner=self._register_owner,
        )
        d = res.to_dict()
        d["events"] = res.messages_scanned
        d["applied"] = res.queued_or_processed
        d["deleted"] = res.skipped_deleted
        d["failed"] = {e["exchange_id"]: e["error"] for e in res.errors}
        return d

    def _hand_over_unlearned(self, tenant_id: str, agent_id: str, run_id: str, people: set[str], *,
                             since_iso: str, defer: set[str] = frozenset(), only_deferred: bool = False) -> int:
        """Right after the switch: each person's chat turns Card V1 had not learned yet are queued for Mem0
        (paid writer calls, booked like any chat save). A rollback before they are saved moves Card V1's
        watermark back before them, so either engine learns each turn once. `people` excludes anyone whose
        memory may not be kept now; a turn live chat already queued for Mem0 is not queued twice; each run
        of the migration hands over again what the last run's rollback gave back. Each turn's record decides:
        a turn already learned or refused is never sent; `defer` people's turns are recorded as held back,
        and only those are sent later (`only_deferred`, from a catch-up)."""
        from zoneinfo import ZoneInfo
        from ..release_b_engines.contract import Exchange
        ctx = self.ctx
        eff = ctx.config_store.resolve_effective(tenant_id, agent_id, budget_ok=True)
        before = now_iso()
        queued = 0
        for cid in sorted(defer):
            turns = ctx.card_v1.unlearned_turns(tenant_id, agent_id, cid, before)
            ctx.jobs.set_turns(tenant_id, agent_id, cid, [str(t["id"]) for t in turns], "deferred")
        for cid in sorted(people):
            if self._erased_since(tenant_id, cid, since_iso):
                continue
            turns = ctx.card_v1.unlearned_turns(tenant_id, agent_id, cid, before)
            turns = self._without_deleted_turns(tenant_id, agent_id, cid, turns)
            states = ctx.jobs.turn_states(tenant_id, agent_id, [str(t["id"]) for t in turns])
            held = ctx.jobs.deferred_turns(tenant_id, agent_id, cid) if only_deferred else set()
            for t in turns:
                st = states.get(str(t["id"]))
                if st in RESOLVED_FOR_REPLAY or (only_deferred and str(t["id"]) not in held):
                    continue
                if ctx.jobs.queued_by_chat(f"{tenant_id}:{agent_id}:{t['id']}"):
                    continue
                obs = datetime.fromisoformat(t["observed_at"].replace("Z", "+00:00")).astimezone(timezone.utc)
                ex = Exchange(f"migration:{run_id}:{t['id']}", t["user"], t["assistant"], obs, "UTC",
                              obs.astimezone(ZoneInfo("UTC")).date().isoformat())
                status = ctx.service.record(eff, Owner(tenant_id, agent_id, cid, t.get("conversation_id")), ex)
                queued += int(status == "queued")
        return queued

    # catch-up and rollback ----------------------------------------------------------------------------

    def catch_up(self, migration_id: str, tenant_id: str, agent_id: str, *, actor: Actor,
                 max_embedding_calls: int = 0, at_iso: str | None = None,
                 messages: Sequence[Mapping[str, Any]] | None = None, db: Any = None,
                 cursor: Any = None, cutoff_at: str | None = None) -> dict[str, Any]:
        """Apply post-copy changes. For reviewed-chat migrations, runs incremental chat catch-up strictly
        after `cutoff_at` without ever touching Card V1 (`companion_memory_facts`)."""
        import json
        if not actor.is_admin():
            raise PermissionDeniedError("Only an Anril admin may run a catch-up")
        row = self.ctx.migration._load_migration_row(migration_id)
        if (row["tenant_id"], row["agent_id"]) != (tenant_id, agent_id):
            from .service import MigrationNotFoundError
            raise MigrationNotFoundError(migration_id)
        with self._agent_lock(tenant_id, agent_id):
            row = self.ctx.migration._load_migration_row(migration_id)
            cfg = self.ctx.config_store.get_agent_config_internal(tenant_id, agent_id)
            if row["status"] != "cut_over" or cfg is None or cfg.engine != self.ctx.target_engine_id:
                raise MigrationStateError("catch_up_not_allowed",
                                          f"Catch-up only runs while this migration serves chat from Mem0 "
                                          f"(it is {row['status']})")
            plan_dict = json.loads(row["plan_json"])
            is_reviewed = self._is_reviewed_mode(plan_dict=plan_dict, row=row)
            meter = MigrationSpendMeter(max(0, int(max_embedding_calls)))
            meter.phase = "catch_up"
            importer = self._importer()
            try:
                at = at_iso or now_iso()
                if is_reviewed:
                    eff_cutoff = self._reviewed_cutoff(plan_dict.get("cutoff_at"))
                    if cutoff_at is not None and self._reviewed_cutoff(cutoff_at) != eff_cutoff:
                        raise MigrationPreflightError(["reviewed_chat_cutoff_changed"])
                    summary = self._run_reviewed_catchup(
                        importer, migration_id, tenant_id, agent_id,
                        cutoff_at=eff_cutoff, messages=messages, db=db, cursor=cursor,
                    )
                else:
                    snap, summary = self._catch_up(importer, tenant_id, agent_id, actor, migration_id,
                                                   self._calls_factory(tenant_id, agent_id, meter), at)
                    # Only the turns the switch held back for a pending forget request, once that person may be
                    # kept again: nothing said on Mem0's watch, nothing already learned or refused.
                    people = self._people_of_agent(tenant_id, agent_id, importer)
                    pending = (snap.source_metadata.get("forget_pending_clients") or ()) if snap is not None else ()
                    summary["turns_handed_to_mem0"] = self._hand_over_unlearned(
                        tenant_id, agent_id, self._run_key(migration_id),
                        people - self._pending_people(people, pending), since_iso=at,
                        only_deferred=True)
            finally:
                importer.close()
        result = {"migration_id": migration_id, "catch_up": summary, "spend": meter.to_dict()}
        mig = self.ctx.migration
        with mig._tx() as conn:
            mig._record_event(conn, migration_id=migration_id, tenant_id=tenant_id, agent_id=agent_id,
                              actor_id=actor.user_id, event_type="migration.live_catch_up", details=result)
        return result

    def _without_deleted_turns(self, tenant_id: str, agent_id: str, user_id: str,
                               turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Record turns behind an owner-delete cutoff before handing chat between engines."""
        if not turns or self.ctx.forgetting is None:
            return turns
        edge = self.ctx.forgetting.memory_write_cutoff(tenant_id, agent_id, user_id)
        if edge is None:
            return turns
        old = [str(turn["id"]) for turn in turns if _parse_ts(turn["observed_at"]).timestamp() <= edge]
        if old:
            self.ctx.jobs.set_turns(tenant_id, agent_id, user_id, old, "not_allowed")
        old_ids = set(old)
        return [turn for turn in turns if str(turn["id"]) not in old_ids]

    def _mark_card_v1(self, migration_id: str, tenant_id: str, agent_id: str, people: set[str]) -> dict[str, Any]:
        """Card V1's watermark for each person: just before the first turn no engine learned (one Mem0 never
        saved, one a migration held back, one said during this undo), or the moment of reading when there is
        none. It never moves back (mark_learned_before), so a retried undo cannot pass chat Card V1 has served
        since: that chat has no record and is the first turn not dealt with. Turns Mem0 learned after the
        watermark are skipped by Card V1's learner itself (the turn record), so nothing is learned twice even
        when an old unsaved turn holds the mark back."""
        ctx = self.ctx
        out: dict[str, Any] = {}
        for cid in sorted(people):
            cut = now_iso()                      # chat after this moment is Card V1's own: never passed
            turns = ctx.card_v1.unlearned_turns(tenant_id, agent_id, cid, cut)
            turns = self._without_deleted_turns(tenant_id, agent_id, cid, turns)
            states = ctx.jobs.turn_states(tenant_id, agent_id, [str(t["id"]) for t in turns])
            first = next((t["observed_at"] for t in turns
                          if states.get(str(t["id"])) not in RESOLVED_FOR_REPLAY), cut)
            out[cid] = ctx.card_v1.mark_learned_before(tenant_id, agent_id, cid, first)
        return out

    def _flip_back(self, importer: Any, migration_id: str, tenant_id: str, agent_id: str, client_ids: list[str],
                   actor: Actor, now: str, *, repair_reviewed_routing: bool = False) -> Any:
        """Restore Card V1 serving and finish an interrupted reviewed rollback."""
        ctx = self.ctx
        cfg = ctx.config_store.get_agent_config_internal(tenant_id, agent_id)
        config_store = ctx.config_store
        if cfg is None or cfg.engine != ctx.target_engine_id:
            if not repair_reviewed_routing or cfg is None or cfg.engine != "card":
                return None
            # Settings commit before routing, so recovery can find chat on Card V1 with
            # a Mem0 route left over from the same migration.
            routing = ctx.migration.cutover_controller.get_state(tenant_id, agent_id)
            if routing.active_engine == "card":
                return None
            if routing.active_engine != ctx.target_engine_id or routing.active_migration_id != migration_id:
                raise MigrationStateError("rollback_routing_conflict", "Routing belongs to another engine or migration")
            config_store = None
        return importer.rollback_preserving_post_cutover_writes(
            migration_id=migration_id, tenant_id=tenant_id, agent_id=agent_id, client_ids=client_ids,
            actor=actor, approved=True, legacy_writer=None, config_store=config_store, now=now)

    def _run_key(self, migration_id: str) -> str:
        """Which run of this migration is (or was last) in progress: the approval it consumed. A migration
        rolled back and run again gets a new one, so its rollback journal and hand-over start afresh."""
        mig = self.ctx.migration
        with mig._lock:
            row = mig._conn.execute("SELECT approval_id FROM migration_run_approvals WHERE migration_id = ? AND "
                                    "used_at IS NOT NULL ORDER BY used_at DESC, rowid DESC LIMIT 1",
                                    (migration_id,)).fetchone()
        return str(row["approval_id"]) if row else "run0"

    def _journal_key(self, migration_id: str) -> str:
        run = self._run_key(migration_id)
        return migration_id if run == "run0" else f"{migration_id}@{run}"

    def _rollback_journal(self):
        mig = self.ctx.migration
        if mig.target is not None:      # Postgres: the journal is the table rollback_writes in the same schema
            from ._pgstore import PgConnection
            return PgConnection(mig.target, "rollback_journal")
        import sqlite3
        conn = sqlite3.connect(f"{self.ctx.migration.path}.rollback_journal.sqlite", isolation_level=None)
        conn.execute("CREATE TABLE IF NOT EXISTS rollback_writes (migration_id TEXT NOT NULL, step TEXT NOT NULL, "
                     "card_fact_id TEXT, done_at TEXT NOT NULL, PRIMARY KEY (migration_id, step))")
        return conn

    def _write_back(self, importer: Any, migration_id: str, tenant_id: str, agent_id: str, people: set[str],
                    at_iso: str, counts: dict[str, int]) -> None:
        """Every Mem0 change of these people goes into Card V1, once.

        A copied fact the person deleted in Mem0 is deleted in Card V1; a copied fact whose text changed
        closes the old Card V1 row and adds the new text; a fact first learned in Mem0 is added. Each write
        has a fixed Card V1 id derived from (migration, step) and is journaled, so a re-run after a crash at
        any point (even between the write and its journal line) finds the row instead of adding it again.
        A person whose long-term memory may no longer be kept gets deletions only, never new facts. A "forget
        me" wins at any moment: each write is checked against the erase marker, and afterwards every row this
        rollback wrote for someone forgotten meanwhile is deleted again. A fact a late save removed from Mem0
        after it was written back is removed from Card V1 too."""
        import json
        from .live_importer import same_text
        mig_row = self.ctx.migration._load_migration_row(migration_id)
        if self._is_reviewed_mode(plan_dict=json.loads(mig_row["plan_json"]), row=mig_row):
            raise CardV1SourceForbiddenError("Card V1 write-back is forbidden for reviewed_chat migrations")
        card = self.ctx.card_v1
        rows = importer.checkpoint.all_records(migration_id)
        copied = {str(r["target_mem0_id"]): r for r in rows
                  if r.get("target_mem0_id") and r.get("status") in ("imported", "imported_delta", "corrected_delta")}
        # People with a forget request still being worked through by Card V1 (writing their facts back could
        # restore what they asked to forget): deletions only.
        blocked = self._pending_people(set(people), card.forget_pending_people(tenant_id, agent_id))
        jkey = self._journal_key(migration_id)   # each run of this migration has its own rollback journal
        journal = self._rollback_journal()

        def forgotten(cid: str, created_at: str | None, text: str | None = None,
                      record_id: str | None = None) -> bool:
            if self.ctx.forgetting is None:
                return False
            ts = _parse_ts(created_at or at_iso)
            return self.ctx.forgetting.is_blocked(tenant_id, cid, source="import", text=text,
                                                  target_id=record_id, item_timestamp=ts).blocked

        def once(step: str, fn: Callable[[str], str | None]) -> bool:
            if journal.execute("SELECT 1 FROM rollback_writes WHERE migration_id=? AND step=?",
                               (jkey, step)).fetchone():
                return False
            fact_id = fn(str(_uuid.uuid5(_CARD_FACT_NS, f"{jkey}:{step}")))
            journal.execute("INSERT OR IGNORE INTO rollback_writes VALUES (?,?,?,?)",
                            (jkey, step, fact_id, now_iso()))
            return True
        try:
            for cid in sorted(people):
                owner = Owner(tenant_id, agent_id, cid)
                views = {v.record_id: v for v in self.ctx.engine.list_records(owner)}
                for tgt, r in copied.items():
                    if str(r.get("client_id") or "") != cid:
                        continue
                    src = str(r["source_record_id"])
                    if tgt not in views:
                        if once(f"del:{src}", lambda _id, src=src: card.delete_fact(tenant_id, agent_id, src)):
                            counts["deleted"] += 1
                    elif (not same_text(r, views[tgt].text) and cid not in blocked
                          and not forgotten(cid, views[tgt].created_at, views[tgt].text, tgt)):
                        text, cut = _card_text(views[tgt].text)
                        once(f"close:{src}", lambda _id, src=src: card.close_fact(tenant_id, agent_id, src,
                                                                                  at_iso=at_iso))
                        if once(f"upd:{tgt}:{_text_tag(text)}", lambda _id, text=text, v=views[tgt]: card.insert_fact(
                                tenant_id, agent_id, cid, text, section=v.kind or "life",
                                created_at=v.created_at or at_iso, fact_id=_id)):
                            counts["changed"] += 1
                            counts["shortened"] += int(cut)
                if cid in blocked:
                    counts["skipped_forget_pending"] += sum(1 for vid in views if vid not in copied)
                    continue
                for vid, view in views.items():
                    if vid in copied:
                        continue
                    text, cut = _card_text(view.text)
                    if not text or forgotten(cid, view.created_at, view.text, vid):
                        continue
                    if once(f"new:{vid}", lambda _id, text=text, view=view: card.insert_fact(
                            tenant_id, agent_id, cid, text, section=view.kind or "life",
                            created_at=view.created_at or at_iso, fact_id=_id)):
                        counts["added"] += 1
                        counts["shortened"] += int(cut)
            # A Mem0-only fact written back earlier and gone from Mem0 since (a save that was still running
            # removed it): it goes from Card V1 too.
            live = {vid for cid in people for vid in
                    (v.record_id for v in self.ctx.engine.list_records(Owner(tenant_id, agent_id, cid)))}
            for step, fact_id in journal.execute("SELECT step, card_fact_id FROM rollback_writes WHERE "
                                                 "migration_id=? AND step LIKE 'new:%'", (jkey,)).fetchall():
                vid = step[len("new:"):]
                if fact_id and vid not in live and once(f"gone:{vid}", lambda _id, f=fact_id: card.delete_fact(
                        tenant_id, agent_id, f)):
                    counts["deleted"] += 1
            # Forgotten while this rollback ran: whatever it wrote for them goes again.
            ids = [str(r[0]) for r in journal.execute("SELECT card_fact_id FROM rollback_writes WHERE migration_id=? "
                                                     "AND card_fact_id IS NOT NULL", (jkey,)).fetchall()]
            for row in card.facts_by_ids(tenant_id, agent_id, ids) if ids else []:
                if forgotten(str(row["end_user_id"]), row.get("created_at"), row.get("text")):
                    card.delete_fact(tenant_id, agent_id, str(row["id"]))
                    counts["removed_after_forget"] = counts.get("removed_after_forget", 0) + 1
        finally:
            journal.close()

    def _wait_for_running_saves(self, tenant_id: str, agent_id: str, target: str) -> None:
        ctx = self.ctx
        deadline = time.monotonic() + max(0.0, ctx.lease_wait_seconds)
        while any(v["leased"] for v in ctx.jobs.unsaved_for_agent(tenant_id, agent_id, target).values()):
            if time.monotonic() >= deadline:
                from .rollback import RollbackBlockedError
                raise RollbackBlockedError("A memory save for this agent is still running; run the rollback "
                                           "again in a minute (chat is already back on Card V1)")
            time.sleep(0.2)

    def _rollback(self, importer: Any, migration_id: str, tenant_id: str, agent_id: str, actor: Actor,
                  at_iso: str, *, window_clock: str | None = None,
                  is_reviewed: bool | None = None,
                  switch_serving_config: bool = False,
                  erase_reviewed_memories: bool = False) -> dict[str, Any]:
        """Put the agent back on Card V1 with nothing lost and nothing learned twice. Resumable at every step.

        For reviewed-chat migrations (`is_reviewed=True`):
        - NEVER reads, overwrites, or restores Card V1 facts over reviewed memories.
        - NEVER wipes Mem0 reviewed memories unless `erase_reviewed_memories=True` is explicitly passed.
        - Switches serving config safely back to `"card"` ONLY if `switch_serving_config=True` (or if the
          switch was unproven, e.g. status == "switching").
        """
        import json
        ctx = self.ctx
        target = ctx.target_engine_id
        row = ctx.migration._load_migration_row(migration_id)
        if is_reviewed is None:
            plan_dict = json.loads(row["plan_json"])
            is_reviewed = self._is_reviewed_mode(plan_dict=plan_dict, row=row)
        proven = row["status"] == "cut_over"

        if is_reviewed:
            do_switch = bool(switch_serving_config) or (not proven)
            if erase_reviewed_memories:
                for cid in sorted(self._people_of_agent(tenant_id, agent_id, importer)):
                    ctx.engine.forget_all(Owner(tenant_id, agent_id, cid))
            if not do_switch:
                return {
                    "rolled_back": False,
                    "switched_serving_config": False,
                    "active_engine": target,
                    "preserved_reviewed_memories": not erase_reviewed_memories,
                    "migration_origin": REVIEWED_SOURCE_KIND,
                    "card_v1_writes": {"deleted": 0, "changed": 0, "added": 0},
                }
            self._set_status(migration_id, "rolling_back", tenant_id, agent_id, actor,
                             {"at": at_iso, "migration_origin": REVIEWED_SOURCE_KIND})
            res = self._flip_back(importer, migration_id, tenant_id, agent_id, [], actor, window_clock or at_iso,
                                  repair_reviewed_routing=True)
            if ctx.jobs is not None:
                self._wait_for_running_saves(tenant_id, agent_id, target)
                ctx.jobs.close_for_engine_switch(tenant_id, agent_id, target, REVIEWED_ROLLBACK_JOB_CODE)
            return {
                "rolled_back": True if res is None else res.rolled_back,
                "switched_serving_config": True,
                "active_engine": "card",
                "fencing_epoch": None if res is None else res.fencing_epoch,
                "preserved_reviewed_memories": not erase_reviewed_memories,
                "migration_origin": REVIEWED_SOURCE_KIND,
                "card_v1_writes": {"deleted": 0, "changed": 0, "added": 0},
            }

        # Only a migration that proved itself (cut_over) keeps chat on Mem0 until its facts are back in Card
        # V1; an unproven switch (or a rollback already under way) moves chat back first, so a failing
        # write-back can never leave an unproven Mem0 serving.
        self._set_status(migration_id, "rolling_back", tenant_id, agent_id, actor, {"at": at_iso})
        res = None
        if not proven:
            # The flip itself needs no person list (no legacy writer is passed) and nothing from Card V1's
            # database, so a blip in the steps below can no longer leave the unproven Mem0 serving. The cost:
            # if the watermarks below fail, Card V1 may relearn a turn Mem0 saved (a duplicate fact) until
            # start-up finishes this rollback.
            res = self._flip_back(importer, migration_id, tenant_id, agent_id, [], actor, window_clock or at_iso)
        people = self._people_of_agent(tenant_id, agent_id, importer)
        counts = {"deleted": 0, "changed": 0, "added": 0, "shortened": 0, "skipped_forget_pending": 0,
                  "people": len(people)}
        if proven:
            self._write_back(importer, migration_id, tenant_id, agent_id, people, at_iso, counts)
        watermarks: dict[str, str | None] = {}
        if ctx.jobs is not None:
            # Before chat moves: Card V1 learns from just before each person's first turn Mem0 has not saved
            # (running saves included), so even a rollback that stops below never makes Card V1 learn a turn
            # Mem0 already turned into memory. Only moves forward; set again once those saves are done.
            watermarks.update(self._mark_card_v1(migration_id, tenant_id, agent_id, people))
        if proven:
            res = self._flip_back(importer, migration_id, tenant_id, agent_id, sorted(people), actor,
                                  window_clock or at_iso)
        if not proven:
            self._write_back(importer, migration_id, tenant_id, agent_id, people, at_iso, counts)
        if ctx.jobs is not None:
            self._wait_for_running_saves(tenant_id, agent_id, target)
            people = self._people_of_agent(tenant_id, agent_id, importer)
            self._write_back(importer, migration_id, tenant_id, agent_id, people, at_iso, counts)
            watermarks.update(self._mark_card_v1(migration_id, tenant_id, agent_id, people))
            counts["turns_left_for_card_v1"] = ctx.jobs.close_for_engine_switch(
                tenant_id, agent_id, target, "moved_to_card_v1_by_rollback")
        else:
            for cid in sorted(people):
                watermarks[cid] = ctx.card_v1.mark_learned_before(tenant_id, agent_id, cid, None)
        counts["people"] = len(people)
        return {"rolled_back": True if res is None else res.rolled_back, "active_engine": "card",
                "fencing_epoch": None if res is None else res.fencing_epoch, "card_v1_writes": counts,
                "watermarks_set": sum(1 for v in watermarks.values() if v)}

    def rollback(self, migration_id: str, tenant_id: str, agent_id: str, *, actor: Actor, approved: bool,
                 at_iso: str | None = None, switch_serving_config: bool = False,
                 erase_reviewed_memories: bool = False) -> dict[str, Any]:
        import json
        from .rollback import RollbackBlockedError
        if not actor.is_admin():
            raise PermissionDeniedError("Only an Anril admin may roll back a migration")
        if not approved:
            raise RollbackBlockedError("Explicit approved=True is required to roll back.")
        row = self.ctx.migration._load_migration_row(migration_id)
        if (row["tenant_id"], row["agent_id"]) != (tenant_id, agent_id):
            from .service import MigrationNotFoundError
            raise MigrationNotFoundError(migration_id)
        with self._agent_lock(tenant_id, agent_id):
            row = self.ctx.migration._load_migration_row(migration_id)
            if row["status"] not in MEM0_SIDE_STATES:
                raise RollbackBlockedError(f"This migration is {row['status']}; only the migration serving chat "
                                           "from Mem0 can be rolled back")
            plan_dict = json.loads(row["plan_json"])
            is_reviewed = self._is_reviewed_mode(plan_dict=plan_dict, row=row)
            at = at_iso or now_iso()
            clock = self._window_clock(row, at)
            importer = self._importer()
            try:
                result = self._rollback(
                    importer, migration_id, tenant_id, agent_id, actor, at,
                    window_clock=clock,
                    is_reviewed=is_reviewed,
                    switch_serving_config=switch_serving_config,
                    erase_reviewed_memories=erase_reviewed_memories,
                )
            finally:
                importer.close()
            if is_reviewed and not result.get("rolled_back"):
                self._journal(migration_id, row["status"], result, "migration.reviewed_rollback_preserved",
                              actor, tenant_id, agent_id)
            else:
                self._journal(migration_id, "rolled_back", result, "migration.live_rolled_back", actor, tenant_id,
                              agent_id)
        return result

    def _window_clock(self, row: Any, at: str) -> str:
        """The time the 7-day rollback window is judged at. A rollback (or an unproven switch) that already
        began is judged at its start, so start-up can always finish it. A new rollback of a migration that
        has served chat from Mem0 past its window is refused before anything is written."""
        import json
        if row["status"] in ("switching", "rolling_back"):
            return str(row["updated_at"] or at)
        until = (json.loads(row["cutover_json"]) if row["cutover_json"] else {}).get("rollback_until")
        if until and _parse_ts(at) > _parse_ts(until):
            raise MigrationStateError("rollback_window_expired",
                                      f"The 7-day rollback window ended at {until}; this agent stays on Mem0 "
                                      "(nothing was changed)")
        return at

    def recover(self, actor: Actor) -> list[dict[str, Any]]:
        """Start-up: a migration left 'switching' or 'rolling_back' by a crash is put back on Card V1 before
        any chat is served. Raises if one cannot be finished (start-up then stops: fail closed)."""
        mig = self.ctx.migration
        with mig._lock:
            rows = [dict(r) for r in mig._conn.execute(
                "SELECT migration_id, tenant_id, agent_id, status FROM migrations WHERE status IN (?, ?)",
                ("switching", "rolling_back")).fetchall()]
        done = []
        for r in rows:
            with self._agent_lock(r["tenant_id"], r["agent_id"]):
                row = mig._load_migration_row(r["migration_id"])
                status = row["status"]
                if status not in ("switching", "rolling_back"):
                    continue   # another instance recovered the migration while we waited for its lock
                if self.ctx.jobs is not None:
                    self.ctx.jobs.release_leases(r["tenant_id"], r["agent_id"], self.ctx.target_engine_id)
                importer = self._importer()
                try:
                    result = self._rollback(importer, r["migration_id"], r["tenant_id"], r["agent_id"], actor,
                                            now_iso(), window_clock=self._window_clock(row, now_iso()))
                finally:
                    importer.close()
                self._journal(r["migration_id"], "switch_not_proven_rolled_back" if status == "switching"
                              else "rolled_back", {**result, "recovered_at_startup": True},
                              "migration.live_recovered_at_startup", actor, r["tenant_id"], r["agent_id"])
                done.append({"migration_id": r["migration_id"], "was": status})
        return done
