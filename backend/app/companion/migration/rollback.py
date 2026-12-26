"""Rehearsable rollback and authorized post-window purge (Release B, Phase 5).

Guarantees:
- Preserves new facts, corrections, and erasures created AFTER cutover.
- NEVER resurrects a fact deleted before OR after cutover (checks deletion tombstones
  in both the previous snapshot namespace and the active post-cutover namespace!).
- Respects `rollback_until` retention window policy.
- Supports authorized admin-only post-window purge of the retired snapshot store.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from ..agent_config import Actor, AgentConfigStore, PermissionDeniedError, check_writer_for_engine_switch
from .copier import EngineNamespaceStore, SnapshotPurgedError
from .cutover import AgentRoutingState, CutoverController
from .planner import MemoryRecord, normalize_text, now_iso, parse_iso


class RollbackBlockedError(RuntimeError):
    """Rollback refused due to missing previous engine, unapproved action, or purged snapshot."""


class RollbackWindowExpiredError(RollbackBlockedError):
    """Rollback attempted after `rollback_until` retention window expired."""


class RollbackWindowActiveError(RuntimeError):
    """Purge refused because the rollback retention window has not expired yet."""


@dataclass(frozen=True)
class RollbackPlan:
    tenant_id: str
    agent_id: str
    from_engine: str
    from_namespace: str
    to_engine: str
    to_namespace: str
    can_rollback: bool
    block_reasons: tuple[str, ...]
    new_fact_ids: tuple[str, ...]
    corrected_ids: tuple[str, ...]
    erasure_ids: tuple[str, ...]
    resurrection_blocked_ids: tuple[str, ...]
    rollback_until: str | None
    checked_at: str
    mutated: bool = False
    migration_origin: str = "card"
    preserve_reviewed_memories: bool = False


@dataclass(frozen=True)
class RollbackResult:
    tenant_id: str
    agent_id: str
    rolled_back: bool
    from_engine: str
    from_namespace: str
    active_engine: str
    active_namespace: str
    fencing_epoch: int
    preserved_new_fact_ids: tuple[str, ...]
    preserved_correction_ids: tuple[str, ...]
    preserved_erasure_ids: tuple[str, ...]
    resurrection_blocked_ids: tuple[str, ...]
    routing_state: AgentRoutingState
    preserved_suppressed_ids: tuple[str, ...] = ()
    migration_origin: str = "card"
    preserve_reviewed_memories: bool = False
    switched_serving_config: bool = True


def _is_reviewed_rollback(
    store: EngineNamespaceStore,
    controller: CutoverController,
    state: AgentRoutingState,
    *,
    migration_origin: str | None = None,
    preserve_reviewed_memories: bool = False,
) -> bool:
    if migration_origin == "reviewed_chat" or preserve_reviewed_memories:
        return True
    if state.previous_engine == "reviewed_chat" or str(state.previous_namespace or "").startswith("reviewed_"):
        return True
    for ev in reversed(controller.list_audit_events(state.tenant_id, state.agent_id)):
        if state.active_migration_id and ev.get("migration_id") not in (None, state.active_migration_id):
            continue
        details = ev.get("details") or {}
        if details.get("migration_origin") == "reviewed_chat" or details.get("preserve_reviewed_memories") is True:
            return True
    for rec in store.list_records(state.active_namespace, state.tenant_id, state.agent_id, include_excluded=True):
        if (rec.metadata or {}).get("migration_origin") == "reviewed_chat":
            return True
    return False


@dataclass(frozen=True)
class PurgeResult:
    tenant_id: str
    agent_id: str
    purged_namespace: str
    records_deleted: int
    purged_by: str
    purged_at: str


def _diff_for_rollback(
    store: EngineNamespaceStore,
    state: AgentRoutingState,
    at_iso: str,
) -> tuple[list[MemoryRecord], list[MemoryRecord], set[str], set[str], list[str]]:
    """Compute (new_facts, corrections, erasures, resurrection_blocked, newly_suppressed)."""
    assert state.previous_namespace is not None
    prev_ns = state.previous_namespace
    curr_ns = state.active_namespace

    prev_records = {
        r.record_id: r
        for r in store.list_records(prev_ns, state.tenant_id, state.agent_id, include_excluded=True, at_iso=at_iso)
    }
    curr_records = {
        r.record_id: r
        for r in store.list_records(curr_ns, state.tenant_id, state.agent_id, include_excluded=True, at_iso=at_iso)
    }

    prev_tombstones = set(store.list_tombstones(prev_ns, state.tenant_id, state.agent_id))
    curr_tombstones = set(store.list_tombstones(curr_ns, state.tenant_id, state.agent_id))
    all_tombstones = prev_tombstones | curr_tombstones

    erasures = set(all_tombstones)
    for rid, rec in curr_records.items():
        if rec.deleted:
            erasures.add(rid)
    for rid, rec in prev_records.items():
        if rec.deleted:
            erasures.add(rid)

    # Track records present in old snapshot that must NEVER be resurrected because of tombstones.
    resurrection_blocked = {rid for rid in prev_records if rid in erasures}

    new_facts: list[MemoryRecord] = []
    corrections: list[MemoryRecord] = []
    newly_suppressed: list[str] = []
    for rid, rec in sorted(curr_records.items()):
        if rid in erasures:
            resurrection_blocked.add(rid)
            continue
        if rec.suppressed:
            prev = prev_records.get(rid)
            if prev is not None and not prev.suppressed:
                newly_suppressed.append(rid)
            continue
        if rec.exclusion_reason(at_iso) is not None:
            continue
        prev = prev_records.get(rid)
        if prev is None:
            new_facts.append(rec)
        else:
            prev_upd = parse_iso(prev.updated_at)
            rec_upd = parse_iso(rec.updated_at)
            newer_ts = (
                rec_upd > prev_upd
                if (prev_upd is not None and rec_upd is not None)
                else rec.updated_at > prev.updated_at
            )
            changed = (
                normalize_text(prev.text) != normalize_text(rec.text)
                or prev.effective_at != rec.effective_at
                or prev.observation_at != rec.observation_at
                or abs(prev.confidence - rec.confidence) > 1e-6
                or prev.certainty != rec.certainty
                or prev.consent_scope != rec.consent_scope
                or len(rec.history) > len(prev.history)
                or newer_ts
            )
            if changed:
                corrections.append(rec)

    return new_facts, corrections, erasures, resurrection_blocked, newly_suppressed


def _apply_config_rollback(
    config_store: AgentConfigStore | None,
    *,
    tenant_id: str,
    agent_id: str,
    target_engine: str,
    actor: Actor,
) -> None:
    if config_store is None:
        return
    existing_cfg = config_store.get_agent_config_internal(tenant_id, agent_id)
    if existing_cfg is None:
        return
    patch: dict[str, Any] = {"engine": target_engine}
    if target_engine == "mem0_oss":
        default_mode = "per_exchange"
        curr_default_mode = "per_exchange" if existing_cfg.engine == "mem0_oss" else "hybrid_batch"
        if (
            existing_cfg.extraction_timing.mode == curr_default_mode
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
    if target_engine == "card" and existing_cfg.writer_mode == "specialised":
        patch["writer_mode"] = "single"
        patch["specialised_writers"] = None
    config_store.update_agent_config(
        tenant_id,
        agent_id,
        patch,
        actor,
        expected_version=existing_cfg.config_version,
        allow_engine_switch=True,
        allow_legacy_rollback=(target_engine == "card"),
    )


def rehearse_rollback(
    *,
    tenant_id: str,
    agent_id: str,
    store: EngineNamespaceStore,
    controller: CutoverController,
    now: str | None = None,
    migration_origin: str | None = None,
    preserve_reviewed_memories: bool = False,
) -> RollbackPlan:
    """Non-mutating rehearsal of a rollback back to the agent's previous engine/namespace."""
    at_iso = now or now_iso()
    state = controller.get_state(tenant_id, agent_id)
    is_reviewed = _is_reviewed_rollback(
        store,
        controller,
        state,
        migration_origin=migration_origin,
        preserve_reviewed_memories=preserve_reviewed_memories,
    )
    origin_label = "reviewed_chat" if is_reviewed else "card"
    reasons: list[str] = []

    if not state.previous_engine or not state.previous_namespace:
        reasons.append("no_previous_engine_recorded")
        return RollbackPlan(
            tenant_id=tenant_id,
            agent_id=agent_id,
            from_engine=state.active_engine,
            from_namespace=state.active_namespace,
            to_engine="",
            to_namespace="",
            can_rollback=False,
            block_reasons=tuple(reasons),
            new_fact_ids=(),
            corrected_ids=(),
            erasure_ids=(),
            resurrection_blocked_ids=(),
            rollback_until=state.rollback_until,
            checked_at=at_iso,
            mutated=False,
            migration_origin=origin_label,
            preserve_reviewed_memories=is_reviewed,
        )

    if state.snapshot_purged_at or store.is_purged(state.previous_namespace):
        reasons.append("previous_snapshot_purged")

    if state.rollback_until:
        rb_dt = parse_iso(state.rollback_until)
        now_dt = parse_iso(at_iso)
        if rb_dt is not None and now_dt is not None and now_dt > rb_dt:
            reasons.append("rollback_window_expired")

    if reasons:
        return RollbackPlan(
            tenant_id=tenant_id,
            agent_id=agent_id,
            from_engine=state.active_engine,
            from_namespace=state.active_namespace,
            to_engine=state.previous_engine,
            to_namespace=state.previous_namespace,
            can_rollback=False,
            block_reasons=tuple(reasons),
            new_fact_ids=(),
            corrected_ids=(),
            erasure_ids=(),
            resurrection_blocked_ids=(),
            rollback_until=state.rollback_until,
            checked_at=at_iso,
            mutated=False,
            migration_origin=origin_label,
            preserve_reviewed_memories=is_reviewed,
        )

    new_facts, corrections, erasures, blocked, newly_suppressed = _diff_for_rollback(store, state, at_iso)
    # Include post-cutover suppressions in blocked preview so callers see them.
    blocked = blocked | set(newly_suppressed)
    if is_reviewed:
        # Reviewed-chat rollback never copies facts back into Card V1 or overwrites reviewed memories.
        new_facts = []
        corrections = []
    return RollbackPlan(
        tenant_id=tenant_id,
        agent_id=agent_id,
        from_engine=state.active_engine,
        from_namespace=state.active_namespace,
        to_engine=("card" if is_reviewed and state.previous_engine == "reviewed_chat" else state.previous_engine),
        to_namespace=state.previous_namespace,
        can_rollback=True,
        block_reasons=(),
        new_fact_ids=tuple(r.record_id for r in new_facts),
        corrected_ids=tuple(r.record_id for r in corrections),
        erasure_ids=tuple(sorted(erasures)),
        resurrection_blocked_ids=tuple(sorted(blocked)),
        rollback_until=state.rollback_until,
        checked_at=at_iso,
        mutated=False,
        migration_origin=origin_label,
        preserve_reviewed_memories=is_reviewed,
    )


def execute_rollback(
    *,
    tenant_id: str,
    agent_id: str,
    store: EngineNamespaceStore,
    controller: CutoverController,
    actor: Actor,
    approved: bool = False,
    config_store: AgentConfigStore | None = None,
    now: str | None = None,
    migration_origin: str | None = None,
    preserve_reviewed_memories: bool = False,
    switch_serving_config: bool = False,
    switch_to_card: bool = False,
    erase_reviewed_memories: bool = False,
) -> RollbackResult:
    """Execute rollback preserving post-cutover facts, corrections, and erasures.

    NEVER resurrects any fact deleted before or after cutover.
    For reviewed-chat migrations (`migration_origin="reviewed_chat"` or
    `preserve_reviewed_memories=True`), NEVER overwrites or restores Card V1 facts over
    reviewed memories, NEVER wipes reviewed memories unless `erase_reviewed_memories=True`,
    and switches serving config back to `"card"` ONLY when explicitly requested.
    """
    if not actor.can_edit_agent(tenant_id):
        raise PermissionDeniedError("Actor is not authorized to roll back this agent")
    if not approved:
        raise RollbackBlockedError("Explicit approval=True is required to execute rollback")
    if erase_reviewed_memories and not actor.is_admin():
        raise PermissionDeniedError("Only Anril admins may explicitly erase reviewed memories during rollback")

    at_iso = now or now_iso()
    state = controller.get_state(tenant_id, agent_id)
    if not state.previous_engine or not state.previous_namespace:
        raise RollbackBlockedError("No previous engine/namespace recorded for rollback")
    if state.snapshot_purged_at or store.is_purged(state.previous_namespace):
        raise SnapshotPurgedError("Cannot roll back: previous snapshot has been purged")
    if state.rollback_until:
        rb_dt = parse_iso(state.rollback_until)
        now_dt = parse_iso(at_iso)
        if rb_dt is not None and now_dt is not None and now_dt > rb_dt:
            raise RollbackWindowExpiredError(
                f"Rollback window expired at {state.rollback_until} (current time: {at_iso})"
            )

    prev_ns = state.previous_namespace
    prev_engine = state.previous_engine
    curr_ns = state.active_namespace
    curr_engine = state.active_engine
    is_reviewed = _is_reviewed_rollback(
        store,
        controller,
        state,
        migration_origin=migration_origin,
        preserve_reviewed_memories=preserve_reviewed_memories,
    )

    if is_reviewed:
        do_switch = bool(switch_serving_config or switch_to_card)
        target_serving_engine = "card" if prev_engine in ("card", "reviewed_chat") else prev_engine
        if do_switch and config_store is not None and target_serving_engine != "card":
            existing_cfg = config_store.get_agent_config_internal(tenant_id, agent_id)
            if existing_cfg is not None:
                policy = config_store.get_policy_internal(tenant_id)
                writer_err = check_writer_for_engine_switch(existing_cfg, policy, target_serving_engine)
                if writer_err is not None:
                    raise RollbackBlockedError(writer_err)

        if erase_reviewed_memories:
            store.purge_namespace(curr_ns, purged_by=actor.user_id, reason="explicit_reviewed_rollback_erasure")

        if not do_switch:
            controller.save_state_internal(
                state,
                migration_id=state.active_migration_id,
                actor_id=actor.user_id,
                action="migration.reviewed_rollback_preserved",
                details={
                    "migration_origin": "reviewed_chat",
                    "preserve_reviewed_memories": True,
                    "switched_serving_config": False,
                    "active_engine": curr_engine,
                    "active_namespace": curr_ns,
                    "reviewed_memories_erased": bool(erase_reviewed_memories),
                },
            )
            return RollbackResult(
                tenant_id=tenant_id,
                agent_id=agent_id,
                rolled_back=False,
                from_engine=curr_engine,
                from_namespace=curr_ns,
                active_engine=curr_engine,
                active_namespace=curr_ns,
                fencing_epoch=state.fencing_epoch,
                preserved_new_fact_ids=(),
                preserved_correction_ids=(),
                preserved_erasure_ids=(),
                resurrection_blocked_ids=(),
                routing_state=state,
                migration_origin="reviewed_chat",
                preserve_reviewed_memories=True,
                switched_serving_config=False,
            )

        _apply_config_rollback(
            config_store,
            tenant_id=tenant_id,
            agent_id=agent_id,
            target_engine=target_serving_engine,
            actor=actor,
        )
        new_epoch = state.fencing_epoch + 1
        rolled_state = AgentRoutingState(
            tenant_id=tenant_id,
            agent_id=agent_id,
            active_engine=target_serving_engine,
            active_namespace=prev_ns,
            fencing_epoch=new_epoch,
            reads_namespace=prev_ns,
            writes_namespace=prev_ns,
            workers_namespace=prev_ns,
            manual_actions_namespace=prev_ns,
            previous_engine=None,
            previous_namespace=None,
            active_migration_id=state.active_migration_id,
            cutover_at=state.cutover_at,
            rollback_until=None,
            snapshot_purged_at=state.snapshot_purged_at,
            updated_at=at_iso,
        )
        controller.save_state_internal(
            rolled_state,
            migration_id=state.active_migration_id,
            actor_id=actor.user_id,
            action="migration.rollback_completed",
            details={
                "migration_origin": "reviewed_chat",
                "preserve_reviewed_memories": True,
                "switched_serving_config": True,
                "from_engine": curr_engine,
                "from_namespace": curr_ns,
                "to_engine": target_serving_engine,
                "to_namespace": prev_ns,
                "fencing_epoch": new_epoch,
                "reviewed_memories_erased": bool(erase_reviewed_memories),
            },
        )
        return RollbackResult(
            tenant_id=tenant_id,
            agent_id=agent_id,
            rolled_back=True,
            from_engine=curr_engine,
            from_namespace=curr_ns,
            active_engine=target_serving_engine,
            active_namespace=prev_ns,
            fencing_epoch=new_epoch,
            preserved_new_fact_ids=(),
            preserved_correction_ids=(),
            preserved_erasure_ids=(),
            resurrection_blocked_ids=(),
            routing_state=rolled_state,
            migration_origin="reviewed_chat",
            preserve_reviewed_memories=True,
            switched_serving_config=True,
        )

    # Refuse BEFORE moving or deleting any facts if rolling back to an engine that requires a valid writer.
    if config_store is not None and prev_engine != "card":
        existing_cfg = config_store.get_agent_config_internal(tenant_id, agent_id)
        if existing_cfg is not None:
            policy = config_store.get_policy_internal(tenant_id)
            writer_err = check_writer_for_engine_switch(existing_cfg, policy, prev_engine)
            if writer_err is not None:
                raise RollbackBlockedError(writer_err)

    new_facts, corrections, erasures, blocked, newly_suppressed = _diff_for_rollback(store, state, at_iso)
    # Include post-cutover suppressions in blocked preview so callers see them.
    blocked = blocked | set(newly_suppressed)

    # 1. Apply ALL deletion tombstones (pre- and post-cutover) onto previous namespace FIRST.
    for rid in sorted(erasures):
        store.delete_record(
            prev_ns,
            tenant_id,
            agent_id,
            rid,
            reason="rollback_preserve_erasure",
            deleted_at=at_iso,
        )

    # 1b. Propagate post-cutover suppression onto previous namespace
    #     so switching routing back can NEVER resurrect a suppressed memory.
    preserved_suppressed: list[str] = []
    for rid in newly_suppressed:
        if rid in erasures:
            continue
        existing = store.get_record(prev_ns, tenant_id, agent_id, rid)
        if existing is None:
            continue
        updated = replace(existing, suppressed=True, updated_at=at_iso)
        store.put_record(prev_ns, updated, allow_resurrect=False)
        blocked.add(rid)
        preserved_suppressed.append(rid)

    # 2. Replay post-cutover corrections (never resurrecting tombstoned facts).
    applied_corrections: list[str] = []
    for rec in corrections:
        if rec.record_id in erasures:
            blocked.add(rec.record_id)
            continue
        if store.put_record(prev_ns, rec, allow_resurrect=False):
            applied_corrections.append(rec.record_id)
        else:
            blocked.add(rec.record_id)

    # 3. Replay post-cutover new facts (never resurrecting tombstoned facts).
    applied_new_facts: list[str] = []
    for rec in new_facts:
        if rec.record_id in erasures:
            blocked.add(rec.record_id)
            continue
        if store.put_record(prev_ns, rec, allow_resurrect=False):
            applied_new_facts.append(rec.record_id)
        else:
            blocked.add(rec.record_id)

    # 4. Sync AgentConfigStore if provided.
    _apply_config_rollback(
        config_store,
        tenant_id=tenant_id,
        agent_id=agent_id,
        target_engine=prev_engine,
        actor=actor,
    )

    # 5. Atomically switch all 4 surfaces back and increment fencing epoch.
    new_epoch = state.fencing_epoch + 1
    rolled_state = AgentRoutingState(
        tenant_id=tenant_id,
        agent_id=agent_id,
        active_engine=prev_engine,
        active_namespace=prev_ns,
        fencing_epoch=new_epoch,
        reads_namespace=prev_ns,
        writes_namespace=prev_ns,
        workers_namespace=prev_ns,
        manual_actions_namespace=prev_ns,
        previous_engine=None,
        previous_namespace=None,
        active_migration_id=state.active_migration_id,
        cutover_at=state.cutover_at,
        rollback_until=None,
        snapshot_purged_at=state.snapshot_purged_at,
        updated_at=at_iso,
    )
    controller.save_state_internal(
        rolled_state,
        migration_id=state.active_migration_id,
        actor_id=actor.user_id,
        action="migration.rollback_completed",
        details={
            "from_engine": curr_engine,
            "from_namespace": curr_ns,
            "to_engine": prev_engine,
            "to_namespace": prev_ns,
            "fencing_epoch": new_epoch,
            "preserved_new_facts": applied_new_facts,
            "preserved_corrections": applied_corrections,
            "preserved_erasures": sorted(erasures),
            "preserved_suppressed": sorted(preserved_suppressed),
            "resurrection_blocked": sorted(blocked),
        },
    )
    return RollbackResult(
        tenant_id=tenant_id,
        agent_id=agent_id,
        rolled_back=True,
        from_engine=curr_engine,
        from_namespace=curr_ns,
        active_engine=prev_engine,
        active_namespace=prev_ns,
        fencing_epoch=new_epoch,
        preserved_new_fact_ids=tuple(applied_new_facts),
        preserved_correction_ids=tuple(applied_corrections),
        preserved_erasure_ids=tuple(sorted(erasures)),
        resurrection_blocked_ids=tuple(sorted(blocked)),
        routing_state=rolled_state,
        preserved_suppressed_ids=tuple(sorted(preserved_suppressed)),
    )


def purge_old_snapshot(
    *,
    tenant_id: str,
    agent_id: str,
    store: EngineNamespaceStore,
    controller: CutoverController,
    actor: Actor,
    authorized: bool = False,
    now: str | None = None,
) -> PurgeResult:
    """Authorized admin-only post-window purge of the retired old snapshot store."""
    if not actor.is_admin():
        raise PermissionDeniedError("Only Anril admins may purge retired migration snapshots")
    if not authorized:
        raise PermissionDeniedError("Explicit authorized=True is required to purge a retired snapshot")

    at_iso = now or now_iso()
    state = controller.get_state(tenant_id, agent_id)
    if not state.previous_namespace:
        raise RollbackBlockedError("No retired snapshot namespace to purge")

    target_ns = state.previous_namespace
    active_surfaces = {
        state.reads_namespace,
        state.writes_namespace,
        state.workers_namespace,
        state.manual_actions_namespace,
    }
    if target_ns in active_surfaces:
        raise RollbackBlockedError("Refusing to purge an actively serving namespace")

    if state.rollback_until:
        rb_dt = parse_iso(state.rollback_until)
        now_dt = parse_iso(at_iso)
        if rb_dt is not None and now_dt is not None and now_dt <= rb_dt:
            raise RollbackWindowActiveError(
                f"Cannot purge snapshot before rollback_until={state.rollback_until} (current time: {at_iso})"
            )

    deleted_count = store.purge_namespace(target_ns, purged_by=actor.user_id, reason="post_window_purge")
    updated = AgentRoutingState(
        tenant_id=state.tenant_id,
        agent_id=state.agent_id,
        active_engine=state.active_engine,
        active_namespace=state.active_namespace,
        fencing_epoch=state.fencing_epoch,
        reads_namespace=state.reads_namespace,
        writes_namespace=state.writes_namespace,
        workers_namespace=state.workers_namespace,
        manual_actions_namespace=state.manual_actions_namespace,
        previous_engine=state.previous_engine,
        previous_namespace=state.previous_namespace,
        active_migration_id=state.active_migration_id,
        cutover_at=state.cutover_at,
        rollback_until=state.rollback_until,
        snapshot_purged_at=at_iso,
        updated_at=at_iso,
    )
    controller.save_state_internal(
        updated,
        migration_id=state.active_migration_id,
        actor_id=actor.user_id,
        action="migration.snapshot_purged",
        details={
            "purged_namespace": target_ns,
            "records_deleted": deleted_count,
            "rollback_until": state.rollback_until,
        },
    )
    return PurgeResult(
        tenant_id=tenant_id,
        agent_id=agent_id,
        purged_namespace=target_ns,
        records_deleted=deleted_count,
        purged_by=actor.user_id,
        purged_at=at_iso,
    )
