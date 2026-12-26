"""Offline Jothidar chat replay and source-based review through the native Mem0 writer."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from math import isfinite
from typing import Callable, Literal
from uuid import UUID

from app.companion.config_catalog import FIXED_EMBEDDING_DIMS, FIXED_EMBEDDING_MODEL, ModelEntry, find_model
from app.companion.jothidar_replay_inventory import Inventory, ReplayItem
from app.companion.jothidar_replay_journal import ReplayJournal
from app.companion.lifecycle.forgetting import ForgettingStore
from app.companion.lifecycle.runtime_router import MemoryPauseTracker
from app.companion.memory_v3.mem0_native import _mem0_user_key, _session_scope_key
from app.companion.memory_v3.mem0_native_runtime import RuntimeIdentity
from app.companion.release_b_engines.contract import (
    Owner, ProviderCallBlocked, ProviderCallUncertain, RecordView, WriterReply, WriterSelection,
)
from app.companion.release_b_engines.jobs import RESOLVED_FOR_REPLAY, JobQueue, turn_id
from app.companion.release_b_engines.mem0_engine import CLIENT_ID, Mem0ReleaseBEngine
from app.companion.release_b_engines.upkeep import UpkeepStore, retire_replaced

REHEARSAL_NAMESPACE = "jothidar_rehearsal"


def picked_writer(model_id: str) -> ModelEntry:
    """The memory writer someone chose. Nothing is chosen for them."""
    entry = find_model(model_id) if isinstance(model_id, str) and model_id else None
    if entry is None or entry.model_id != model_id or not entry.can_write:
        raise ValueError("Pick a memory writer from Anril's list")
    return entry


@dataclass(frozen=True)
class SimulatedReceipt:
    receipt_id: UUID
    model_id: str
    actual_microinr: int
    output: WriterReply | list[float] = field(repr=False)


@dataclass(frozen=True)
class RehearsalTransport:
    """Injected test fixtures for the paid edge. No transport or credentials are configured here."""

    estimate: Callable[[str, str, object], int]
    respond: Callable[[str, str, object], SimulatedReceipt]


class _ReplayCalls:
    def __init__(self, journal: ReplayJournal, item: ReplayItem, transport: RehearsalTransport,
                 check_source: Callable[[], None], attempt: int, writer_model_id: str) -> None:
        self.journal = journal
        self.writer_model_id = writer_model_id
        self.item = item
        self.transport = transport
        self.check_source = check_source
        self.attempt = attempt

    def _call(self, role: str, model: str, payload: object, key: str):
        self.check_source()
        bound = self.transport.estimate(role, model, payload)
        call_id = f"{key}:attempt:{self.attempt}"
        self.journal.reserve(self.item.source_id, call_id, role, model, bound, attempt=self.attempt)
        receipt = self.transport.respond(role, model, payload)
        if not isinstance(receipt, SimulatedReceipt):
            raise ProviderCallUncertain("replay_receipt_missing")
        self.journal.settle(call_id, receipt.actual_microinr, receipt.receipt_id)
        if receipt.model_id != model:
            raise ProviderCallUncertain("replay_model_mismatch")
        self.check_source()
        self.journal.check_attempt(self.item.source_id, self.attempt)
        return receipt.output

    def write(self, messages, *, model_id, idempotency_key, max_output_tokens, json_mode=True,
              writer_role="single") -> WriterReply:
        if model_id != self.writer_model_id or writer_role != "single":
            raise ProviderCallBlocked("replay_writer_mismatch")
        reply = self._call("writer", model_id, (messages, max_output_tokens, json_mode), idempotency_key)
        if not isinstance(reply, WriterReply) or reply.model_id != model_id:
            raise ProviderCallUncertain("replay_invalid_writer_reply")
        return reply

    def embed(self, text: str, *, kind, idempotency_key) -> list[float]:
        vector = self._call("embedding", FIXED_EMBEDDING_MODEL, (text, kind), idempotency_key)
        if (not isinstance(vector, list) or len(vector) != FIXED_EMBEDDING_DIMS
                or any(type(number) not in (float, int) or not isfinite(number) for number in vector)):
            raise ProviderCallUncertain("replay_invalid_embedding")
        return vector


def rehearsal_storage_scope(owner: Owner) -> tuple[str, str]:
    """(user key, session key) of one person's records in the rehearsal namespace."""
    scope = RuntimeIdentity(environment=REHEARSAL_NAMESPACE, tenant_id=owner.tenant_id, client_id=CLIENT_ID,
                            user_id=owner.user_id, profile_id=owner.user_id, agent_id=owner.agent_id,
                            conversation_id=owner.conversation_id).to_scope()
    user_key = _mem0_user_key(scope)
    return user_key, _session_scope_key(user_key, owner.agent_id)


ReviewVerdict = Literal["supported", "wrong", "made_up", "outdated"]


@dataclass(frozen=True)
class PersonReview:
    inspected_exchanges: frozenset[str]
    record_verdicts: dict[str, ReviewVerdict]
    missed_facts: int


class JothidarReplay:
    def __init__(self, journal: ReplayJournal, transport: RehearsalTransport, *, writer_model_id: str) -> None:
        self.writer_model_id = picked_writer(writer_model_id).model_id
        if not isinstance(transport, RehearsalTransport):
            raise TypeError("Only a rehearsal transport is supported")
        self.journal = journal
        self.transport = transport
        self.jobs = JobQueue(journal.target)
        self.pause = MemoryPauseTracker(journal.target)
        self.forgetting = ForgettingStore(journal.target)
        self.upkeep = UpkeepStore(journal.target)
        self.engine = Mem0ReleaseBEngine.open_production(journal.target, environment=REHEARSAL_NAMESPACE)

    def close(self) -> None:
        self.engine.close()
        self.jobs.close()
        self.pause.close()
        self.forgetting.close()
        self.upkeep.close()

    def retry_verified_unchanged_target(self, item: ReplayItem, verification_ref: UUID) -> None:
        """Re-arm a paused exchange whose rehearsal scope is unchanged after its previous worker stopped."""
        if (item.owner.tenant_id, item.owner.agent_id) != self.journal.keys:
            raise ValueError("Storage verification is outside the rehearsal scope")
        self._check_item(item)
        replacement = Mem0ReleaseBEngine.open_production(self.journal.target, environment=REHEARSAL_NAMESPACE)
        try:
            self.journal._retry_verified_unchanged_target(
                item, verification_ref, storage_scope=self._storage_scope(item.owner),
            )
        except BaseException:
            replacement.close()
            raise
        self.engine.close()
        self.engine = replacement

    def _storage_scope(self, owner: Owner) -> tuple[str, str]:
        return rehearsal_storage_scope(owner)

    def _retire(self, owner: Owner) -> None:
        """The same step a live save ends with: a newer fact takes the old one's place."""
        retire_replaced(
            self.engine, owner, self.upkeep, run_id="replay", now=datetime.now(timezone.utc).timestamp(),
            is_blocked=lambda text, when: self.forgetting.is_blocked(
                owner.tenant_id, owner.user_id, source="old_chat", text=text, item_timestamp=when).blocked)

    def _check_item(self, item: ReplayItem) -> None:
        owner = item.owner
        at = item.exchange.observed_at
        message_id = turn_id(item.user_message_id)
        state = self.jobs.turn_states(owner.tenant_id, owner.agent_id, [message_id]).get(message_id)
        if state in RESOLVED_FOR_REPLAY:
            error = ProviderCallUncertain if state == "uncertain" else ProviderCallBlocked
            raise error(f"replay_source_turn_{state}")
        cutoff = self.forgetting.memory_write_cutoff(owner.tenant_id, owner.agent_id, owner.user_id)
        if cutoff is not None and at.timestamp() <= cutoff:
            raise ProviderCallBlocked("replay_memory_write_cutoff")
        if self.pause.is_in_off_period(owner.tenant_id, owner.agent_id, at):
            raise ProviderCallBlocked("replay_source_turn_paused")
        if self.pause.is_in_off_period(owner.tenant_id, owner.agent_id, datetime.now(timezone.utc)):
            raise ProviderCallBlocked("replay_source_currently_paused")
        if self.forgetting.is_blocked(
            owner.tenant_id, owner.user_id, source="old_chat", text=item.exchange.user_text,
            target_id=item.user_message_id, item_timestamp=at,
        ).blocked:
            raise ProviderCallBlocked("replay_source_turn_forgotten")

    @staticmethod
    def _source_guard(inventory: Inventory, active_revision: Callable[[], str]) -> Callable[[], None]:
        def check_source() -> None:
            if active_revision() != inventory.control_revision:
                raise ProviderCallBlocked("replay_source_controls_changed")

        return check_source

    def run(self, inventory: Inventory, *, active_revision: Callable[[], str],
            max_exchanges: int | None = None) -> dict:
        """Process validated exchanges in person order, leaving ambiguity parked for review."""
        if max_exchanges is not None and (type(max_exchanges) is not int or max_exchanges <= 0):
            raise ValueError("Replay limit must be positive")
        check_source = self._source_guard(inventory, active_revision)
        check_source()
        self.journal.require_same_writer(self.writer_model_id)
        pending = self.journal.pending(inventory)
        # Check all source turns before opening a replay so changes require an updated inventory.
        for item in inventory.items:
            self._check_item(item)
        processed = 0
        for item in pending[:max_exchanges]:
            def check_turn() -> None:
                check_source()
                self._check_item(item)

            check_turn()
            attempt = self.journal.claim(item, storage_scope=self._storage_scope(item.owner))
            if attempt is None:
                continue
            calls = _ReplayCalls(self.journal, item, self.transport, check_turn, attempt, self.writer_model_id)
            outcome = self.engine.save_exchanges(
                item.owner, [item.exchange],
                writer=WriterSelection("single", single_model_id=self.writer_model_id), calls=calls,
            )
            if outcome.status not in ("stored", "nothing_to_store") or outcome.code == "deduplicated":
                self.journal.finish(item.source_id, None, attempt=attempt)
                return {
                    **self.journal.report(), "processed_exchanges": processed,
                    "stopped": "exchange_requires_reconciliation", "engine_outcome": outcome.status,
                    "dispatch_budget_exhausted": outcome.code == "replay_budget_exhausted",
                    "inventory": inventory.report(),
                }
            check_turn()
            self._retire(item.owner)
            self.journal.finish(item.source_id, outcome.status, attempt=attempt)
            processed += 1
        if not self.journal.pending(inventory):   # a run that died just before replacing is made up for here
            for owner in {item.owner.user_id: item.owner for item in inventory.items}.values():
                check_source()
                self._retire(owner)
        return {**self.journal.report(), "processed_exchanges": processed, "inventory": inventory.report()}

    def audit(self, inventory: Inventory, *, active_revision: Callable[[], str],
              review: Callable[[Owner, tuple[ReplayItem, ...], tuple[RecordView, ...]], PersonReview]) -> dict:
        """Require a review of every eligible exchange and each of that profile's stored records."""
        check_source = self._source_guard(inventory, active_revision)
        check_source()
        if self.journal.pending(inventory):
            raise ProviderCallBlocked("replay_snapshot_incomplete")
        exchanges_by_customer = defaultdict(list)
        for item in inventory.items:
            self._check_item(item)
            exchanges_by_customer[item.owner.user_id].append(item)
        counts = Counter()
        for person, source in exchanges_by_customer.items():
            check_source()
            owner = Owner(inventory.scope.tenant_id, inventory.scope.agent_id, person)
            records = tuple(self.engine.list_records(owner))
            finding = review(owner, tuple(source), records)
            if (finding.inspected_exchanges != {item.source_id for item in source}
                    or set(finding.record_verdicts) != {record.record_id for record in records}
                    or any(verdict not in ("supported", "wrong", "made_up", "outdated")
                           for verdict in finding.record_verdicts.values())
                    or type(finding.missed_facts) is not int or finding.missed_facts < 0):
                raise ValueError("Review must cover each scoped source exchange and stored record")
            counts.update(finding.record_verdicts.values())
            counts["missed"] += finding.missed_facts
        check_source()
        if self.journal.pending(inventory):
            raise ProviderCallBlocked("replay_snapshot_incomplete")
        return {
            "reviewed_profiles": len(exchanges_by_customer),
            "reviewed_exchanges": len(inventory.items),
            **{key: counts[key] for key in ("supported", "wrong", "made_up", "outdated", "missed")},
            "snapshot_passed": bool(exchanges_by_customer) and not any(
                counts[key] for key in ("wrong", "made_up", "outdated", "missed")
            ),
            "full_quality_verified": False,
            "inventory": inventory.report(),
            "offline_rehearsal": True,
        }
