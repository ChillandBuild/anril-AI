"""Release B memory service: the gates around the real engines.

Reply path (fast): retrieve() asks the agent's real engine for context; record() only adds a durable job.
Worker path (later): run_once() claims one person's due work, re-checks everything that may have changed
since the reply (settings, engine, memory switch, pause window, forgetting markers, budget), then
hands the exchanges to the real engine with gateway-backed paid calls.

Nothing here extracts, ranks or stores memories itself: that is the engine's job.
"""

from __future__ import annotations

from app.companion import request_diagnostics

import hashlib
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from .. import config_catalog as catalog
from ..agent_config import AgentConfigStore, EffectiveConfig, build_effective_extraction_instructions
from ..gateway.interface import UnifiedGateway
from ..lifecycle.forgetting import ForgettingStore
from ..lifecycle.runtime_router import MemoryPauseTracker, emergency_memory_off_enabled
from .contract import (Exchange, MemoryEngine, Owner, ProviderCallBlocked, ProviderCallUncertain, Retrieved,
                       RetrievedItem, SaveOutcome, WriterSelection)
from . import retrieval_plus as rplus
from .jobs import NOT_KEPT_AT_SAVE, RESOLVED_FOR_REPLAY, Job, JobQueue, turn_id
from .provider_calls import GatewayProviderCalls
from . import upkeep as upkeep_mod

logger = logging.getLogger(__name__)


class _ChatCutoffRecheckUnavailable(RuntimeError):
    """A dispatched save still needs its post-write chat cutoff check."""


def _ts(dt: datetime) -> float:
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


def writer_selection(cfg) -> WriterSelection:
    if cfg.writer_mode == "specialised" and cfg.specialised_writers:
        return WriterSelection("specialised", specialised=dict(cfg.specialised_writers))
    return WriterSelection("single", single_model_id=cfg.writer_model_id)


def _writer_snapshot_for_job(eff: EffectiveConfig) -> dict[str, Any]:
    """Capture the writer selected when an exchange was queued so later config edits don't rewrite it."""
    if eff.writer_mode == "specialised" and eff.specialised_writers:
        return {
            "writer_mode": "specialised",
            "writer_model_id": None,
            "specialised_writers": dict(eff.specialised_writers),
        }
    return {
        "writer_mode": "single",
        "writer_model_id": eff.writer_model_id,
        "specialised_writers": None,
    }


def _writer_key(payload: dict[str, Any], cfg) -> tuple[str, str | None, tuple[tuple[str, str], ...]]:
    if "writer_mode" in payload or "writer_model_id" in payload:
        mode = str(payload.get("writer_mode") or "single")
        spec = tuple(sorted((payload.get("specialised_writers") or {}).items()))
        return (mode, payload.get("writer_model_id"), spec)
    ws = writer_selection(cfg)
    return (ws.mode, ws.single_model_id, tuple(sorted((ws.specialised or {}).items())))


def _writer_from_key(key: tuple[str, str | None, tuple[tuple[str, str], ...]]) -> WriterSelection:
    mode, mid, spec = key
    if mode == "specialised" and spec:
        return WriterSelection("specialised", specialised=dict(spec))
    return WriterSelection("single", single_model_id=mid)


def _queued_writer_block_reason(writer: WriterSelection, eff: EffectiveConfig, policy) -> str | None:
    """Validate the writer retained on a queued job without silently substituting a newer writer."""
    if writer.mode == "single":
        mid = writer.single_model_id
        if not mid:
            return "writer_model_not_chosen"
        entry = catalog.find_model(mid)
        if entry is None or not entry.can_write:
            return f"writer_model_retired:{mid}"
        if entry.verification_status == "blocked":
            return f"writer_model_blocked:{mid}"
        if policy is not None and mid not in policy.allowed_writer_models:
            return f"writer_model_not_allowed:{mid}"
        return None
    if not writer.specialised:
        return "writer_model_not_chosen"
    for mid in writer.specialised.values():
        entry = catalog.find_model(mid)
        if entry is None or not entry.can_write:
            return f"writer_model_retired:{mid}"
        if entry.verification_status == "blocked":
            return f"writer_model_blocked:{mid}"
        if policy is not None and mid not in policy.allowed_writer_models:
            return f"writer_model_not_allowed:{mid}"
    return None


def _config_block_reason(eff: EffectiveConfig) -> str | None:
    """Return a non-dropping block code when settings prevent running a memory writer."""
    retired = next((r for r in eff.unavailable_reasons if r.startswith("writer_model_retired:")), None)
    if retired:
        return retired
    if eff.writer_mode == "single" and eff.writer_model_id:
        entry = catalog.find_model(eff.writer_model_id)
        if entry is None or not entry.can_write:
            return f"writer_model_retired:{eff.writer_model_id}"
    if eff.mode == "configuration_required":
        return eff.unavailable_reasons[0] if eff.unavailable_reasons else "configuration_required"
    return None


def _tidy_writer_reason(cfg, eff: EffectiveConfig) -> str | None:
    """Skip upkeep without spending when the configured writer is missing or retired."""
    if not cfg.writer_model_id:
        return "no_writer_model"
    if cfg.writer_mode == "single":
        entry = catalog.find_model(cfg.writer_model_id)
        if entry is None or not entry.can_write:
            return "writer_model_retired"
    if any(r.startswith("writer_model_retired:") for r in eff.unavailable_reasons):
        return "writer_model_retired"
    return None


@dataclass
class WorkResult:
    status: str                  # stored | nothing_to_store | skipped | blocked | uncertain | failed | idle
    owner: Owner | None = None
    engine: str | None = None
    jobs: int = 0
    code: str | None = None
    outcome: SaveOutcome | None = None
    calls: list[dict] = field(default_factory=list)


class MemoryService:
    def __init__(self, *, engines: dict[str, MemoryEngine], jobs: JobQueue,
                 config_store: AgentConfigStore, gateway: UnifiedGateway, ledger, forgetting: ForgettingStore,
                 pause: MemoryPauseTracker, lab: Callable[[dict], None] | None = None,
                 clock: Callable[[], float] = time.time,
                 before_chat_cutoff: Callable[[Owner, dict[str, str]], set[str]] | None = None,
                 upkeep: "upkeep_mod.UpkeepStore | None" = None) -> None:
        self.engines, self.jobs = engines, jobs
        self.config_store, self.gateway, self.ledger = config_store, gateway, ledger
        self.forgetting, self.pause, self.lab, self.clock = forgetting, pause, lab, clock
        # (owner, {turn id: observed_at}) -> the turns at or before the person's chat cutoff (an owner deleted a
        # memory: no engine reads chat from before that moment). None only where no chat store exists.
        self.before_chat_cutoff = before_chat_cutoff
        # Card dates and the archive of tidied cards (growing-memory upkeep); None where it is not set up.
        self.upkeep = upkeep
        # Set at start-up: MigrationService.erase_copies(tenant, agent=None, user=None, record_id=, text=).
        self.erase_copies: Callable[..., None] | None = None
        # Phase 4C access tracker for recency/frequency prioritisation (evicted on forget/erase).
        self.access_tracker = rplus.AccessTracker()
        # One person's memory is changed by one thread at a time: a save and that person's tidy-up never overlap
        # (a save deletes what appeared during it when a delete lands meanwhile; a tidy-up adds merged cards).
        self._owner_locks: dict[tuple[str, str, str], threading.Lock] = {}
        self._owner_locks_guard = threading.Lock()

    def _owner_lock(self, owner: Owner) -> threading.Lock:
        with self._owner_locks_guard:
            return self._owner_locks.setdefault((owner.tenant_id, owner.agent_id, owner.user_id), threading.Lock())

    # --- shared checks -------------------------------------------------------------------------------

    def engine_for(self, engine_id: str) -> MemoryEngine:
        engine = self.engines.get(engine_id)
        if engine is None:
            raise ProviderCallBlocked("engine_unavailable", f"{engine_id} is not running here")
        return engine

    def memory_allowed(self, eff: EffectiveConfig, owner: Owner) -> str | None:
        """None when long-term memory may run for this person now; else the reason it may not."""
        if emergency_memory_off_enabled():
            return "emergency_off"
        if not eff.memory_enabled:
            return "memory_disabled"
        return None

    def calls_for(self, owner: Owner, engine: str, worker_id: str | None = None) -> GatewayProviderCalls:
        return GatewayProviderCalls(self.gateway, self.config_store, owner, engine=engine, ledger=self.ledger,
                                    worker_id=worker_id, on_call=self._lab_call)

    def _lab_call(self, owner: Owner, record: dict) -> None:
        self._emit(owner, stage=f"provider_{record.get('role')}", outcome=record.get("outcome"),
                   model=record.get("actual_model") or record.get("model"), route=record.get("route"),
                   funding=record.get("funding"), cost_pico=record.get("cost_pico"),
                   reservation=record.get("reservation"))

    def _emit(self, owner: Owner, **fields: Any) -> None:
        if self.lab is None:
            return
        try:
            if "origin" not in fields:   # the Memory Lab session this chat turn belongs to, if any
                from app.companion import memory_lab
                fields["origin"] = memory_lab.origin_for(owner.tenant_id)
            self.lab({"tenantId": owner.tenant_id, "agentId": owner.agent_id, "conversationId": owner.conversation_id,
                      "at": datetime.now(timezone.utc).isoformat(), **fields})
        except Exception:
            logger.debug("release_b: lab event dropped")

    # --- reply path ----------------------------------------------------------------------------------

    def retrieve(self, eff: EffectiveConfig, owner: Owner, message: str, *, now: datetime,
                 turn_key: str, limit: int = 8,
                 filter_categories: tuple[str, ...] = (),
                 date_from: str | None = None,
                 date_to: str | None = None) -> Retrieved:
        reason = self.memory_allowed(eff, owner)
        if reason:
            self._emit(owner, engine=eff.engine, stage="retrieval", outcome="skipped", code=reason)
            return Retrieved(context_text="")
        engine = self.engine_for(eff.engine)
        calls = self.calls_for(owner, eff.engine)
        ret_cfg = dict(getattr(eff, "retrieval_config", None) or {})
        cat_cfg = dict(getattr(eff, "memory_categories", None) or {})
        decay_cfg = dict(getattr(eff, "memory_decay", None) or {})
        effective_limit = int(ret_cfg.get("max_results", limit)) if ret_cfg else limit
        phase4_on = bool(
            cat_cfg.get("enabled")
            or decay_cfg.get("enabled")
            or ret_cfg.get("hybrid_enabled")
            or ret_cfg.get("rerank_enabled")
            or ret_cfg.get("cross_language_enabled")
            or ret_cfg.get("latest_valid_only")
            or float(ret_cfg.get("min_relevance") or 0.0) > 0.0
            or filter_categories
            or date_from
            or date_to
        )
        # A card whose event is over is left out before ranking matters: ask for that many more, then drop them.
        expired = self.upkeep.expired_ids(owner, now) if self.upkeep is not None else set()
        fetch_limit = (max(limit, effective_limit) + len(expired)) * (2 if phase4_on else 1)
        try:
            got = engine.retrieve(owner, message, calls=_KeyedCalls(calls, turn_key), now=now,
                                  limit=fetch_limit)
        except ProviderCallBlocked as exc:
            request_diagnostics.failed("memory_retrieval")
            self._emit(owner, engine=eff.engine, stage="retrieval", outcome="blocked", code=exc.code)
            return Retrieved(context_text="")
        request_diagnostics.retrieved(len(got.items))
        current = [i for i in got.items if i.record_id not in expired]
        kept = self.forgetting.filter_items(
            owner.tenant_id, owner.user_id,
            [{"id": i.record_id, "text": i.text, "timestamp": _when(i.created_at), "item": i} for i in current],
            source="cache")
        candidates = [k["item"] for k in kept]
        if phase4_on:
            partial_ids: set[str] = set()
            if ret_cfg.get("latest_valid_only") and hasattr(engine, "list_records"):
                partial_ids = {r.record_id for r in engine.list_records(owner) if getattr(r, "partially_outdated", False)}
            ranked, diag = rplus.rerank_items(
                message,
                candidates,
                now=now,
                hybrid_enabled=bool(ret_cfg.get("hybrid_enabled", False)),
                hybrid_semantic_weight=float(ret_cfg.get("hybrid_semantic_weight", 0.7)),
                rerank_enabled=bool(ret_cfg.get("rerank_enabled", False)),
                cross_language_enabled=bool(ret_cfg.get("cross_language_enabled", False)),
                min_relevance=float(ret_cfg.get("min_relevance", 0.0)),
                max_results=effective_limit,
                latest_valid_only=bool(ret_cfg.get("latest_valid_only", False)),
                date_from=date_from,
                date_to=date_to,
                filter_categories=filter_categories,
                custom_categories=tuple(cat_cfg.get("custom_categories") or ()),
                decay_enabled=bool(decay_cfg.get("enabled", False)),
                half_life_days=float(decay_cfg.get("half_life_days", 90.0)),
                recency_boost=float(decay_cfg.get("recency_boost", 0.15)),
                frequency_boost=float(decay_cfg.get("frequency_boost", 0.10)),
                permanent_categories=tuple(decay_cfg.get("permanent_categories") or ("personal", "family", "boundaries", "health")),
                min_decay_floor=float(decay_cfg.get("min_decay_floor", 0.25)),
                partially_outdated_ids=partial_ids,
                access_stats=self.access_tracker.get_map(owner.tenant_id, owner.agent_id, owner.user_id),
            )
            got.items = [
                RetrievedItem(
                    record_id=r.item.record_id,
                    text=r.item.text,
                    score=r.final_score,
                    created_at=r.item.created_at,
                    categories=r.categories if cat_cfg.get("enabled") else (),
                    score_details=r.diagnostic(),
                )
                for r in ranked
            ]
            got.diagnostics = diag
            got.context_text = "\n".join(f"- {i.text}" for i in got.items)
            if decay_cfg.get("enabled") and got.items:
                self.access_tracker.record_access(
                    owner.tenant_id, owner.agent_id, owner.user_id,
                    [i.record_id for i in got.items], at=now.timestamp(),
                )
        else:
            candidates = candidates[:limit]
            if len(candidates) != len(got.items):   # expired, forgotten or over the limit: leave it out
                got.items = candidates
                got.context_text = "\n".join(f"- {i.text}" for i in got.items)
        self._emit(owner, engine=eff.engine, stage="retrieval", outcome="passed" if got.items else "no_memory",
                   kept=len(got.items), ids=[i.record_id for i in got.items][:20], trace=got.native_trace)
        return got

    def record(self, eff: EffectiveConfig, owner: Owner, exchange: Exchange, *, flush_now: bool = False) -> str:
        """Queue a completed exchange. Returns 'queued', 'duplicate' or the reason it was not kept."""
        reason = self.memory_allowed(eff, owner)
        if reason:
            self._emit(owner, engine=eff.engine, stage="queue", outcome="skipped", code=reason)
            return reason
        payload = {"exchange_id": exchange.exchange_id, "user": exchange.user_text,
                   "assistant": exchange.assistant_text, "observed_at": exchange.observed_at.isoformat(),
                   "tz": exchange.timezone_name, "said_on": exchange.said_on,
                   **_writer_snapshot_for_job(eff)}
        from app.companion import memory_lab
        if origin := memory_lab.origin_for(owner.tenant_id):   # the worker runs later, outside this chat
            payload["lab_origin"] = list(origin)
        now = self.clock()
        timing = dict(eff.extraction_timing or {})
        mode = timing.get("mode") or "per_exchange"
        added = self.jobs.enqueue(f"{owner.tenant_id}:{owner.agent_id}:{exchange.exchange_id}", owner, eff.engine,
                                  payload, config_version=eff.config_version, not_before=now)
        if not added:
            return "duplicate"
        if mode == "hybrid_batch" and not flush_now:
            waiting = self.jobs.pending_count(owner)
            batch_size = timing.get("batch_size") or 5
            if waiting < batch_size:
                inactivity = timing.get("inactivity_seconds")
                self.jobs.schedule_owner(owner, at=now + (10 if inactivity is None else inactivity),
                                         cap_after_first=timing.get("max_delay_seconds") or 30)
            else:
                self.jobs.schedule_owner(owner, at=now)
        else:
            self.jobs.schedule_owner(owner, at=now)
        self._emit(owner, engine=eff.engine, stage="queue", outcome="queued", timing=mode)
        return "queued"

    # --- worker path ---------------------------------------------------------------------------------

    def run_once(self, worker_id: str | None = None, *, only: Owner | None = None) -> WorkResult:
        worker_id = worker_id or f"w-{uuid.uuid4().hex[:8]}"
        batch = self.jobs.claim_batch(worker_id, only=only)
        if not batch:
            return WorkResult("idle")
        owner, engine_id = batch[0].owner, batch[0].engine
        try:
            with self._owner_lock(owner):
                result = self._work(batch, worker_id)
        except _ChatCutoffRecheckUnavailable:
            # Keep the writing receipt until cleanup can run. Reclaiming the job must
            # recheck the saved records, without sending the writer again.
            code = "chat_cutoff_recheck_unread"
            self.jobs.wait_for_store(batch, worker_id, code)
            return WorkResult("failed", owner, engine_id, len(batch), code)
        except Exception as exc:   # a bug in one person's work must not stop everyone else's
            logger.error("release_b: memory job failed (%s)", type(exc).__name__)
            self.jobs.retry_later(batch, worker_id, type(exc).__name__)
            return WorkResult("failed", owner, engine_id, len(batch), type(exc).__name__)
        return result

    def _work(self, batch: list[Job], worker_id: str) -> WorkResult:
        owner, engine_id = batch[0].owner, batch[0].engine
        self._clean_interrupted(batch)
        cfg = self.config_store.get_agent_config_internal(owner.tenant_id, owner.agent_id)
        if cfg is None or cfg.engine != engine_id:
            self.jobs.park(batch, worker_id, "engine_changed")
            return WorkResult("skipped", owner, engine_id, len(batch), "engine_changed")
        eff = self.config_store.resolve_effective(owner.tenant_id, owner.agent_id, budget_ok=True)
        reason = self.memory_allowed(eff, owner)
        if reason:
            self.jobs.done(batch, worker_id, f"skipped:{reason}")
            self._emit(owner, engine=engine_id, stage="writer", outcome="skipped", code=reason)
            return WorkResult("skipped", owner, engine_id, len(batch), reason)
        # Retain each queued job's original writer: split the batch on the first writer boundary
        # so jobs queued before a model change still finish on the writer selected when sent.
        chosen_key = _writer_key(batch[0].payload, cfg)
        split_at = next((i for i, j in enumerate(batch) if _writer_key(j.payload, cfg) != chosen_key), len(batch))
        if split_at < len(batch):
            self.jobs.requeue_prefix_split(batch[split_at:], worker_id)
            batch = batch[:split_at]
        queued_writer = _writer_from_key(chosen_key)
        policy = self.config_store.get_policy_internal(owner.tenant_id)
        block_reason = _config_block_reason(eff) or _queued_writer_block_reason(queued_writer, eff, policy)
        if block_reason:
            self.jobs.park(batch, worker_id, block_reason)
            self._emit(owner, engine=engine_id, stage="writer", outcome="blocked", code=block_reason)
            return WorkResult("blocked", owner, engine_id, len(batch), block_reason)
        try:
            cut = self._cut_turns(owner, {turn_id(j.key): j.payload["observed_at"] for j in batch})
        except Exception as exc:   # unreadable: never saved blind, and never given up on for it
            self.jobs.wait_for_store(batch, worker_id, f"chat_cutoff_unread:{type(exc).__name__}")
            self._emit(owner, engine=engine_id, stage="writer", outcome="skipped", code="chat_cutoff_unread")
            return WorkResult("skipped", owner, engine_id, len(batch), "chat_cutoff_unread")
        states = self.jobs.turn_states(owner.tenant_id, owner.agent_id, [turn_id(j.key) for j in batch])
        # A stale lease can have a durable receipt, or an interrupted write awaiting reconciliation.
        pending = [j for j in batch if states.get(turn_id(j.key)) not in RESOLVED_FOR_REPLAY]
        finished = [j for j in batch if states.get(turn_id(j.key)) in ("learned", "not_allowed")]
        interrupted = [j for j in batch if states.get(turn_id(j.key)) in ("writing", "uncertain")]
        if finished:
            self.jobs.done(finished, worker_id, "already_processed")
        if interrupted:
            self.jobs.set_turns(owner.tenant_id, owner.agent_id, owner.user_id,
                                [turn_id(j.key) for j in interrupted], "uncertain")
            self.jobs.park(interrupted, worker_id, "interrupted_write")
        if not pending:
            if interrupted:
                return WorkResult("uncertain", owner, engine_id, len(batch), "interrupted_write")
            return WorkResult("nothing_to_store", owner, engine_id, len(batch), "already_processed")
        exchanges: list[Exchange] = []
        for job in pending:
            p = job.payload
            at = datetime.fromisoformat(p["observed_at"])
            if (turn_id(job.key) in cut or self.pause.is_in_off_period(owner.tenant_id, owner.agent_id, at)
                    or self.forgetting.is_blocked(owner.tenant_id, owner.user_id, source="queued_job",
                                                  text=p["user"], item_timestamp=at).blocked):
                cut.add(turn_id(job.key))
                continue
            exchanges.append(Exchange(p["exchange_id"], p["user"], p["assistant"], at, p["tz"], p["said_on"]))
        if cut:
            self.jobs.set_turns(owner.tenant_id, owner.agent_id, owner.user_id, sorted(cut), "not_allowed")
        if not exchanges:
            self.jobs.done(pending, worker_id, "skipped:all_blocked")
            return WorkResult("skipped", owner, engine_id, len(batch), "all_blocked")
        calls = self.calls_for(owner, engine_id, worker_id)
        engine = self.engine_for(engine_id)
        before = {r.record_id for r in engine.list_records(owner)}
        by_exchange = {job.payload["exchange_id"]: job for job in pending}
        said = {ex.exchange_id: ex for ex in exchanges}
        seen = set(before)
        started: list[tuple[Job, int]] = []

        def begin_exchange(exchange_id: str) -> bool:
            job = by_exchange[exchange_id]
            if not self.jobs.begin_write(job, worker_id):
                return False
            started.append((job, len(calls.calls)))
            return True

        def finish_exchange(exchange_id: str) -> None:
            """Clean up, then record: once an exchange counts as learned, nobody looks at it again."""
            self._purge_blocked(owner, engine_id, None, [said[exchange_id]], before=seen)
            self._purge_cut(owner, engine_id, None, [said[exchange_id]], before=seen)
            self._retire_replaced(owner, engine_id)
            seen.update(r.record_id for r in engine.list_records(owner))
            self.jobs.finish_write(by_exchange[exchange_id], worker_id)

        calls.begin_exchange, calls.finish_exchange = begin_exchange, finish_exchange
        outcome = None
        extra_instructions = build_effective_extraction_instructions(cfg)
        try:
            if extra_instructions:
                outcome = engine.save_exchanges(owner, exchanges, writer=queued_writer, calls=calls,
                                                custom_instructions=extra_instructions)
            else:
                outcome = engine.save_exchanges(owner, exchanges, writer=queued_writer, calls=calls)
        finally:
            # Runs even when the engine stored something and then raised: a forget-me or a deleted
            # character that arrived while the writer ran must still win.
            self._purge_blocked(owner, engine_id, outcome, exchanges, before=before)
            self._purge_cut(owner, engine_id, outcome, exchanges, before=before)
        succeeded = outcome.status in ("stored", "nothing_to_store")
        completed = outcome.completed_exchange_ids
        if completed is None and succeeded:
            completed = [ex.exchange_id for ex in exchanges]   # engines with only a batch outcome
        if completed:
            # Persist receipts before ending leases, so a restart or rollback cannot replay them.
            self.jobs.set_turns(owner.tenant_id, owner.agent_id, owner.user_id,
                                [turn_id(ex_id) for ex_id in completed], "learned")
        unknown = outcome.uncertain_exchange_id
        if unknown is None and outcome.status == "uncertain" and len(exchanges) == 1:
            unknown = exchanges[0].exchange_id
        if unknown:
            self.jobs.set_turns(owner.tenant_id, owner.agent_id, owner.user_id,
                                [turn_id(unknown)], "uncertain")
        if not succeeded and started:
            job, first_call = started[-1]
            ex_id = job.payload["exchange_id"]
            if ex_id not in (completed or ()) and ex_id != unknown:
                mid = turn_id(job.key)
                if outcome.status == "blocked" and all(c.get("outcome") == "blocked" for c in calls.calls[first_call:]):
                    self.jobs.clear_blocked_write(job, worker_id, states.get(mid))
                else:
                    self.jobs.set_turns(owner.tenant_id, owner.agent_id, owner.user_id, [mid], "uncertain")
        if succeeded:
            self.jobs.done(pending, worker_id, outcome.status)
        else:
            self._end_stopped_batch(pending, worker_id, outcome, completed=set(completed or ()), cut=cut,
                                    started={job.seq for job, _first in started})
        origin = next((tuple(j.payload["lab_origin"]) for j in batch if j.payload.get("lab_origin")), None)
        self._emit(owner, engine=engine_id, stage="writer", outcome=outcome.status, code=outcome.code, origin=origin,
                   models=sorted({c.get("actual_model") or c.get("model") for c in calls.calls if c.get("role") == "writer"}
                                 - {None}),
                   cost_pico=sum(int(c.get("cost_pico") or 0) for c in calls.calls),
                   funding=next((c.get("funding") for c in calls.calls if c.get("funding")), None),
                   route=next((c.get("route") for c in calls.calls if c.get("role") == "writer" and c.get("route")),
                              None),
                   config_version=cfg.config_version, writer_mode=cfg.writer_mode,
                   requested_models=sorted(set((cfg.specialised_writers or {}).values())
                                           if cfg.writer_mode == "specialised" else {cfg.writer_model_id} - {None}),
                   requested=outcome.writers_requested, ran=outcome.writers_ran, stored=len(outcome.stored_ids),
                   updated=len(outcome.updated_ids), deleted=len(outcome.deleted_ids), rejected=outcome.rejected,
                   llm_calls=outcome.llm_calls, embed_calls=outcome.embed_calls, trace=outcome.native_trace)
        return WorkResult(outcome.status, owner, engine_id, len(batch), outcome.code, outcome, calls.calls)

    def _end_stopped_batch(self, pending: list[Job], worker_id: str, outcome: SaveOutcome, *, completed: set[str],
                           cut: set[str], started: set[int]) -> None:
        """The batch stopped part-way. Each exchange gets the ending it earned, not the ending of the one
        that stopped."""
        kept = [j for j in pending if j.payload["exchange_id"] in completed]
        refused = [j for j in pending if turn_id(j.key) in cut and j not in kept]
        left = [j for j in pending if j not in kept and j not in refused]
        code = outcome.code or outcome.status
        if kept:
            self.jobs.done(kept, worker_id, "stored")
        if refused:
            self.jobs.done(refused, worker_id, NOT_KEPT_AT_SAVE[0])
        if outcome.status == "blocked":
            self.jobs.retry_later(left, worker_id, code)
            return
        # Uncertain or failed: what was sent may already be paid for, so a person decides. What was never
        # sent goes back in the queue, behind a wait, so a dead provider cannot eat it one by one.
        unsent = [j for j in left if started and j.seq not in started]
        if unsent:
            self.jobs.wait_for_store(unsent, worker_id, "batch_stopped_before_this")
        self.jobs.park([j for j in left if j not in unsent], worker_id, code)

    def _clean_interrupted(self, batch: list[Job]) -> None:
        """A save that was running when its server died may have stored something and never checked whether the
        person asked to forget it meanwhile. That check runs now, on the records made since that save began.
        (Nothing else is saved for this person before it: their work is claimed oldest first.)"""
        since = self.jobs.writing_since(batch)
        for job in batch:
            began = since.get(turn_id(job.key))
            engine = self.engines.get(job.engine)
            if began is None or engine is None:
                continue
            older = {r.record_id for r in engine.list_records(job.owner)   # an undated record is not from this save
                     if (made := _when(r.created_at)) is None or made.timestamp() < began}
            p = job.payload
            exchange = [Exchange(p["exchange_id"], p["user"], p["assistant"],
                                 datetime.fromisoformat(p["observed_at"]), p["tz"], p["said_on"])]
            self._purge_blocked(job.owner, job.engine, None, exchange, before=older)
            self._purge_cut(job.owner, job.engine, None, exchange, before=older)

    def _retire_replaced(self, owner: Owner, engine_id: str) -> None:
        """An old value a newer one replaced leaves now. A failure never undoes the save, which is already paid
        for: every save looks at all the person's memories, so the next one makes up for it."""
        if self.upkeep is None:
            logger.warning("Old memories are not replaced: there is no store for the kept copies")
            return
        try:
            upkeep_mod.retire_replaced(
                self.engine_for(engine_id), owner, self.upkeep, run_id=uuid.uuid4().hex[:16], now=time.time(),
                is_blocked=lambda text, when: self.forgetting.is_blocked(
                    owner.tenant_id, owner.user_id, source="queued_job", text=text, item_timestamp=when).blocked)
        except Exception as exc:
            logger.warning("Old memories are not replaced yet: %s", type(exc).__name__)

    def _purge_blocked(self, owner: Owner, engine_id: str, outcome: SaveOutcome | None,
                       exchanges: list[Exchange] = (), *, before: set[str] | None = None) -> None:
        """A forget that arrived while the writer ran: anything matching it is deleted at once.

        New ids are what the engine reported, plus anything present now that was not there before the
        save (so an engine that stored and then raised is covered too). A character deleted meanwhile
        (its settings gone): everything of this person with it goes."""
        engine = self.engine_for(engine_id)
        if self.config_store.get_agent_config_internal(owner.tenant_id, owner.agent_id) is None:
            engine.forget_all(owner)
            if self.upkeep is not None:
                self.upkeep.erase(owner.tenant_id, agent_id=owner.agent_id)
            return
        new_ids = set(outcome.stored_ids) | set(outcome.updated_ids) if outcome is not None else set()
        if before is not None:
            new_ids |= {r.record_id for r in engine.list_records(owner)} - before
        if not new_ids:
            return
        # What this batch wrote was said when its messages were said: a forget-me after that time does not
        # touch it, one before it does (the person asked to be forgotten, then the old job finished).
        said = max((_when(e.observed_at.isoformat()) for e in exchanges), default=None)
        for rec in engine.list_records(owner):
            if rec.record_id in new_ids and self.forgetting.is_blocked(
                    owner.tenant_id, owner.user_id, source="queued_job", text=rec.text,
                    target_id=rec.record_id, item_timestamp=said).blocked:
                engine.forget_one(owner, rec.record_id)

    def _cut_turns(self, owner: Owner, turns: dict[str, str]) -> set[str]:
        cut = self.before_chat_cutoff(owner, turns) if self.before_chat_cutoff else set()
        edge = self.forgetting.memory_write_cutoff(owner.tenant_id, owner.agent_id, owner.user_id)
        if edge is not None:
            cut.update(turn for turn, observed in turns.items() if _when(observed).timestamp() <= edge)
        return cut

    def _purge_cut(self, owner: Owner, engine_id: str, outcome: SaveOutcome | None, exchanges: list[Exchange],
                   *, before: set[str]) -> None:
        """An owner deleted a memory while the writer ran: the chat this batch was learnt from is behind the
        person's new cutoff, so what the batch newly stored goes. (Records it only updated stay: they held
        older memories too.) A cutoff read failure leaves the write unfinished so cleanup can retry."""
        if not exchanges:
            return
        try:
            cut = self._cut_turns(owner, {turn_id(e.exchange_id): e.observed_at.isoformat() for e in exchanges})
        except Exception as exc:
            logger.error("release_b: chat cutoff unreadable after a save; a delete during it is not re-checked (%s)",
                         type(exc).__name__)
            self._emit(owner, engine=engine_id, stage="writer", outcome="failed", code="chat_cutoff_recheck_unread")
            raise _ChatCutoffRecheckUnavailable from None
        if not cut:
            return
        engine = self.engine_for(engine_id)
        new_ids = {r.record_id for r in engine.list_records(owner)} - before
        if outcome is not None and outcome.stored_ids_by_exchange is not None:
            safe_ids = {rid for exchange_id, ids in outcome.stored_ids_by_exchange.items()
                        if turn_id(exchange_id) not in cut for rid in ids}
            new_ids.update(outcome.stored_ids)
            new_ids.difference_update(safe_ids)
        elif outcome is not None:
            new_ids.update(outcome.stored_ids)
        for rid in sorted(new_ids):
            engine.forget_one(owner, rid)
        self.jobs.set_turns(owner.tenant_id, owner.agent_id, owner.user_id, sorted(cut), "not_allowed")

    # --- weekly tidy-up (growing-memory upkeep) -------------------------------------------------------

    def run_upkeep_once(self, worker_id: str | None = None, *, now: datetime) -> str:
        """Tidy one person whose turn has come: they chatted since their last tidy-up and that was a week ago
        or more (or never). 'tidied', 'skipped', 'failed', or 'idle' when nobody is due. One writer call per
        person through the spending ledger; dates, retirements and merges as upkeep.tidy_cards applies them."""
        if self.upkeep is None:
            return "idle"
        at = _ts(now)
        for owner, engine_id, last_seen in self.jobs.owners_seen():
            last = self.upkeep.last_run(owner)
            if last is not None and (last_seen <= last or at - last < upkeep_mod.TIDY_EVERY_SECONDS):
                continue
            if self.jobs.is_being_saved(owner):    # by another server; the lock below only covers this one
                continue
            lock = self._owner_lock(owner)
            if not lock.acquire(blocking=False):   # their save is running: they get their turn later
                continue
            try:
                status = self._tidy(owner, engine_id, worker_id or f"t-{uuid.uuid4().hex[:8]}", now)
            except ProviderCallUncertain as exc:   # may be paid already: never retried on its own; logged
                logger.error("release_b: memory tidy-up uncertain (%s); not retried this week", exc.code)
                self._emit(owner, engine=engine_id, stage="upkeep", outcome="uncertain", code=exc.code)
                self.upkeep.mark_run(owner, at)
                return "failed"
            except Exception as exc:   # retried in an hour, at most MAX_FAILURES times a week
                code = getattr(exc, "code", None) or type(exc).__name__
                gave_up = self.upkeep.mark_failure(owner, at)
                logger.error("release_b: memory tidy-up failed (%s)%s", code, "; waiting a week" if gave_up else "")
                self._emit(owner, engine=engine_id, stage="upkeep", outcome="failed", code=code, gave_up=gave_up)
                return "failed"
            finally:
                lock.release()
            return status
        return "idle"

    def _tidy(self, owner: Owner, engine_id: str, worker_id: str, now: datetime) -> str:
        at = _ts(now)
        cfg = self.config_store.get_agent_config_internal(owner.tenant_id, owner.agent_id)
        reason = None
        if cfg is None or cfg.engine != engine_id:
            reason = "engine_changed"
        else:
            eff = self.config_store.resolve_effective(owner.tenant_id, owner.agent_id, budget_ok=True)
            reason = (self.memory_allowed(eff, owner)
                      or (None if getattr(cfg, "weekly_tidy_enabled", True) else "weekly_tidy_disabled")
                      or ("memory_paused" if self.pause.is_in_off_period(owner.tenant_id, owner.agent_id, now) else None)
                      or _tidy_writer_reason(cfg, eff))
        engine = self.engines.get(engine_id)
        if reason is None and engine is None:
            reason = "engine_unavailable"
        cards = engine.list_records(owner) if reason is None else []
        if reason is None and not cards:
            reason = "no_memories"
        if reason:
            self.upkeep.mark_run(owner, at)
            self._emit(owner, engine=engine_id, stage="upkeep", outcome="skipped", code=reason)
            return "skipped"

        def blocked(text: str, when: datetime | None) -> bool:
            return self.forgetting.is_blocked(owner.tenant_id, owner.user_id, source="queued_job", text=text,
                                              item_timestamp=when).blocked

        cards = [c for c in cards if not blocked(c.text, upkeep_mod.learnt_at(c.created_at))]
        calls = self.calls_for(owner, engine_id, worker_id)
        # One key per person, week and try: a crash-and-retry of the same try is not charged twice by the gateway.
        week = int(at // upkeep_mod.TIDY_EVERY_SECONDS)
        run_id = hashlib.sha256(f"{owner.tenant_id}:{owner.agent_id}:{owner.user_id}:{week}:"
                                f"{self.upkeep.failures(owner)}".encode()).hexdigest()[:16]
        try:
            report = upkeep_mod.tidy_cards(
                engine, owner, cards, calls=calls, model_id=cfg.writer_model_id, upkeep=self.upkeep,
                is_blocked=blocked, now=now, zone=self._zone_of(owner), run_id=run_id,
                allow_merge=len(cards) > upkeep_mod.MERGE_FROM_CARDS)
        finally:
            # A character deleted while the writer ran: nothing of this person with it may stay, archive included.
            if self.config_store.get_agent_config_internal(owner.tenant_id, owner.agent_id) is None:
                engine.forget_all(owner)
                self.upkeep.erase(owner.tenant_id, agent_id=owner.agent_id)
        self.upkeep.mark_run(owner, at)
        self._emit(owner, engine=engine_id, stage="upkeep", outcome="tidied", cards=len(cards), **report,
                   cost_pico=sum(int(c.get("cost_pico") or 0) for c in calls.calls))
        return "tidied"

    def _zone_of(self, owner: Owner):
        """The person's time zone, from their latest queued chat turn (each one carries it); UTC when none is
        kept or it is unknown, which the lab event shows."""
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        name = self.jobs.latest_timezone(owner)
        if not name:
            self._emit(owner, stage="upkeep", outcome="zone_unknown", code="no_zone_kept")
            return ZoneInfo("UTC")
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            self._emit(owner, stage="upkeep", outcome="zone_unknown", code="zone_unknown")
            return ZoneInfo("UTC")

    # --- forgetting & retention ----------------------------------------------------------------------

    def forget_one(self, engine_id: str, owner: Owner, record_id: str) -> bool:
        """Forget one memory. False when this person has no such memory.

        A marker is written first, so the same fact learnt again later (a queued job, a retried batch,
        Mem0's own re-extraction after a restart) is deleted as soon as it reappears.
        """
        from app.companion.lifecycle.forgetting import hash_content, hash_ref
        engine = self.engine_for(engine_id)
        match = next((r for r in engine.list_records(owner) if r.record_id == record_id), None)
        if match is None:
            return False
        now = datetime.fromtimestamp(self.clock(), timezone.utc)
        # The incoming exchange can paraphrase the deleted fact, so text hashes alone cannot
        # protect queued extraction. Fence old exchanges here without changing the chat window.
        marker = self.forgetting.create_marker(
            tenant_id=owner.tenant_id, end_user_id=owner.user_id, action_kind="forget_fact",
            content_hash=hash_content(match.text), target_ref_hash=hash_ref(record_id),
            cutoff_at=now.isoformat(), now=now, agent_id=owner.agent_id)
        if self.erase_copies is not None:   # first: if this raises the memory is still listed, so it can be retried
            self.erase_copies(owner.tenant_id, owner.agent_id, owner.user_id, record_id=record_id, text=match.text)
        engine.forget_one(owner, record_id)
        gone = engine.verify_absent(owner, [record_id])
        self.forgetting.update_marker_status(marker.marker_id, status="verified" if gone else "failed",
                                             verified_at=now.isoformat() if gone else None,
                                             error_type=None if gone else "still_present")
        if not gone:
            raise RuntimeError("The memory is still there after forgetting")
        if self.upkeep is not None:   # copies the tidy-up archived (any agent), and what a merge folded into it
            self.upkeep.forget_text(owner.tenant_id, owner.user_id, hash_content(match.text))
            self.upkeep.forget_merged(owner, {record_id})
        self.access_tracker.forget(owner.tenant_id, owner.agent_id, owner.user_id, record_id)
        return True

    def forget_all(self, engine_id: str, owner: Owner, *, all_agents: bool = False) -> int:
        self.jobs.erase(owner.tenant_id, None if all_agents else owner.agent_id, owner.user_id)
        engine = self.engine_for(engine_id)
        removed = engine.forget_all(owner, all_agents=all_agents)
        if engine.list_records(owner):
            raise RuntimeError("Some memories are still there after forgetting")
        if self.upkeep is not None:
            self.upkeep.erase(owner.tenant_id, None if all_agents else owner.agent_id, owner.user_id)
        if self.erase_copies is not None:
            self.erase_copies(owner.tenant_id, None if all_agents else owner.agent_id, owner.user_id)
        self.access_tracker.forget(owner.tenant_id, None if all_agents else owner.agent_id, owner.user_id)
        return removed


    def erase_person(self, tenant_id: str, user_id: str) -> int:
        """'Forget me' for one person, every agent and engine: queued exchanges, then stored memory.

        An erase-all marker goes in first, so anything of theirs a worker is writing right now is deleted
        the moment it lands. Raises if anything is still found afterwards.
        """
        now = datetime.fromtimestamp(self.clock(), timezone.utc)
        marker = self.forgetting.create_marker(tenant_id=tenant_id, end_user_id=user_id, action_kind="erase_all",
                                               content_hash=None, target_ref_hash=None,
                                               cutoff_at=now.isoformat(), now=now)
        self.jobs.erase(tenant_id, None, user_id)
        removed = 0
        agents = {o.agent_id for o, _e in self.jobs.owners() if o.tenant_id == tenant_id and o.user_id == user_id}
        for engine_id, engine in self.engines.items():
            removed += engine.forget_all(Owner(tenant_id, "*", user_id), all_agents=True)
            for agent_id in agents:
                if engine.list_records(Owner(tenant_id, agent_id, user_id)):
                    self.forgetting.update_marker_status(marker.marker_id, status="failed", error_type="still_present")
                    raise RuntimeError("Some memories are still there after forgetting")
        if self.upkeep is not None:
            self.upkeep.erase(tenant_id, user_id=user_id)
        if self.erase_copies is not None:
            try:
                self.erase_copies(tenant_id, user_id=user_id)
            except Exception:
                self.forgetting.update_marker_status(marker.marker_id, status="failed", error_type="copies_left")
                raise
        self.forgetting.update_marker_status(marker.marker_id, status="verified", verified_at=now.isoformat())
        self.access_tracker.forget(tenant_id, user_id=user_id)
        return removed


    def erase_agent(self, tenant_id: str, agent_id: str) -> int:
        """A deleted character: every person's memories with it, in every engine, plus its queued text.
        Its settings go only once the memories are gone (so a failure can be retried), then everything is
        wiped once more: a save that finished in between is caught, and one finishing later sees the
        settings gone and deletes what it wrote."""
        people = {o.user_id for o, _e in self.jobs.owners() if o.tenant_id == tenant_id and o.agent_id == agent_id}
        self.jobs.erase(tenant_id, agent_id, None)

        def wipe() -> int:
            n = 0
            if self.upkeep is not None:
                self.upkeep.erase(tenant_id, agent_id=agent_id)
            for engine in self.engines.values():
                for user_id in people:
                    owner = Owner(tenant_id, agent_id, user_id)
                    n += engine.forget_all(owner)
                    if engine.list_records(owner):
                        raise RuntimeError("Some memories are still there after deleting the character")
                n += self._sweep(engine, tenant_id, agent_id)
            if self.erase_copies is not None:
                self.erase_copies(tenant_id, agent_id)
            return n
        removed = wipe()
        self.config_store.delete_agent_config(tenant_id, agent_id)
        removed += wipe()
        self.jobs.forget_owners(tenant_id, agent_id)
        self.access_tracker.forget(tenant_id, agent_id=agent_id)
        return removed

    @staticmethod
    def _sweep(engine, tenant_id: str, agent_id: str | None = None) -> int:
        """Whatever is stored for a deleted client or character about people the queue never knew."""
        sweep = getattr(engine, "erase_partition", None)
        return sweep(tenant_id, agent_id) if sweep is not None else 0

    def erase_tenant(self, tenant_id: str) -> int:
        """A deleted client: everyone's memories with every character, in every engine, and all queued text."""
        people = {o.user_id for o, _e in self.jobs.owners() if o.tenant_id == tenant_id}
        removed = sum(self.erase_person(tenant_id, user_id) for user_id in sorted(people))
        if self.upkeep is not None:   # people who never had a queued turn (migrated) included
            self.upkeep.erase(tenant_id)
        self.jobs.erase(tenant_id, None, None)
        removed += sum(self._sweep(engine, tenant_id) for engine in self.engines.values())
        if self.erase_copies is not None:
            self.erase_copies(tenant_id)
        self.config_store.delete_tenant_configs(tenant_id)
        self.jobs.forget_owners(tenant_id, None)
        self.access_tracker.forget(tenant_id)
        return removed


class _KeyedCalls:
    """Retrieval embeds get keys tied to the turn, so a retried turn cannot pay twice."""

    def __init__(self, calls: GatewayProviderCalls, turn_key: str) -> None:
        self._calls, self._turn, self._n = calls, turn_key, 0

    def write(self, *args, **kwargs):
        raise ProviderCallBlocked("no_writer_on_reply_path", "Retrieval must not run a memory writer")

    def embed(self, text, *, kind, idempotency_key):
        self._n += 1
        key = hashlib.sha256(f"{self._turn}:{idempotency_key}:{self._n}".encode()).hexdigest()[:32]
        return self._calls.embed(text, kind=kind, idempotency_key=f"q:{key}")


def _when(value: str | None) -> datetime | None:
    """An ISO time with a zone, or None when missing or unreadable (the forget check then treats it as old)."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return dt if dt.utcoffset() is not None else None
