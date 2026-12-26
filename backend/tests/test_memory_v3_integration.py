"""Integrated offline end-to-end tests covering every demonstration in
Anril-Offline-Build-Plan.md Section 4:
1. Message -> reply -> queued save -> immediate follow-up -> worker drain -> next turn recall
2. Ownership & correction (same display name, tentative ambiguity, delivery-gated clarification)
3. Failure recovery (provider error, truncated 696/700 fragment, invalid JSON, worker restart)
4. Privacy & deletion (cross-tenant/profile isolation, chart invalidation, tombstone fencing)
5. Operational safety (default-off flags, isolated shadow mode, rollback, budget enforcement)
6. Evidence quality (network blocker + v3_harness fault detection)
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from app.companion.memory_v3.adapters import ImprovedAnrilAdapter, resolve_engine_adapter
from app.companion.memory_v3.clients import (
    astrotamil_client_config,
    generic_client_config,
    invalidate_birth_chart,
    kelir_client_config,
    record_astro_prediction,
    record_birth_profile,
)
from app.companion.memory_v3.contracts import (
    AmbiguityState,
    MemoryKind,
    MemoryStatus,
    Provenance,
    Scope,
    ScopeError,
    WriterOp,
    WriterOpType,
    WriterTask,
)
from app.companion.memory_v3.inspector import inspect_request
from app.companion.memory_v3.memory_search import HybridMemorySearch, LocalFakeEmbedder
from app.companion.memory_v3.memory_store import LocalMemoryStore
from app.companion.memory_v3.ops import (
    CostTracker,
    MetricsCollector,
    RolloutConfig,
    RolloutController,
    ShadowRunner,
    snapshot_store_state,
)
from app.companion.memory_v3.orchestrator import MemoryV3Orchestrator
from app.companion.memory_v3.writers import (
    GeminiWriterAdapter,
    WriterRouter,
    WriterTimeoutError,
)
from evals.companion_memory.v3_harness import block_network, run_fault_injection_suite

T0 = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)


def _make_stack(*, writer_fn, rollout_config: RolloutConfig | None = None, cost_cap_inr: float | None = None):
    store = LocalMemoryStore()
    search = HybridMemorySearch(store, embedder=LocalFakeEmbedder())
    writer = GeminiWriterAdapter(model_id="gemini-3.1-flash-lite", response_fn=writer_fn)
    router = WriterRouter({WriterTask.EXTRACTION: writer, WriterTask.CORRECTION: writer}, max_retries=0)
    rollout = RolloutController(rollout_config or RolloutConfig())
    metrics = MetricsCollector()
    cost = CostTracker(global_limit_inr=cost_cap_inr)
    shadow_store = LocalMemoryStore()
    shadow_search = HybridMemorySearch(shadow_store, embedder=LocalFakeEmbedder())
    shadow = ShadowRunner(
        store,
        shadow_store=shadow_store,
        shadow_search=shadow_search,
        fake_provider=lambda scope, msg, ctx: f"[shadow:{scope.namespace}] {msg[:20]}",
        rollout=rollout,
        cost_tracker=cost,
    )
    orch = MemoryV3Orchestrator(
        store=store,
        search=search,
        writer_router=router,
        rollout=rollout,
        metrics=metrics,
        cost_tracker=cost,
        shadow_runner=shadow,
    )
    return orch, store, search, shadow_store, rollout, metrics, cost


def test_demo_1_message_to_reply_to_memory_and_immediate_followup():
    """Turn 1 replies & queues save; immediate Turn 2 works BEFORE worker runs;
    worker drains; Turn 3 retrieves saved fact with source_message_id + clean inspector trace.
    """
    kelir = kelir_client_config()
    scope = Scope(tenant_id=kelir.tenant_id, user_id="u-1", profile_id="p-1", agent_id=kelir.agent_id)

    def fake_writer(scope, task, messages, existing):
        msg_id = messages[0]["message_id"]
        return json.dumps({
            "schema_version": "1.0",
            "ops": [{
                "op": "add",
                "kind": "fact",
                "value": "User lives in Madurai and works night shift.",
                "source_message_id": msg_id,
                "original_language": "ta-en",
                "provenance": "user_statement",
                "sensitivity": "normal",
                "ambiguity": "confirmed",
                "subject": "self",
                "entity_id": "self",
                "relationship": "self",
                "slot": "city_and_shift",
                "importance": 0.9,
            }],
        })

    async def _run():
        orch, store, search, _, rollout, metrics, cost = _make_stack(writer_fn=fake_writer)
        # Default-off preserves legacy "card"
        assert rollout.select_engine(scope) == "card"

        async def ok_reply(attempt, lang, msgs):
            return ("Puriyudhu, Madurai night shift kashtam dhaan.", {"finish_reason": "STOP"})

        # Turn 1: saves message to inbox, does NOT block reply on extraction
        t1 = await orch.process_turn(
            config=kelir,
            scope=scope,
            message="Naan Madurai la irukken, night shift job.",
            reply_provider=ok_reply,
            now=T0,
        )
        assert t1.outcome.delivered is True
        assert t1.queued_message_id is not None
        assert store.list_records(scope, now=T0) == []  # async: not extracted yet!

        # Turn 2: immediate follow-up works BEFORE worker finishes via recent_unsaved
        t2 = await orch.process_turn(
            config=kelir,
            scope=scope,
            message="En shift pathi marandhuradha.",
            recent_unsaved=[{"role": "user", "content": "Naan Madurai la irukken, night shift job."}],
            reply_provider=ok_reply,
            now=T0 + timedelta(seconds=15),
            queue_for_memory=False,
        )
        assert "Madurai" in t2.context.assembled_prompt
        assert t2.outcome.delivered is True

        # Now background worker drains queued Turn 1
        worker_results = await orch.drain_memory(scope, now=T0 + timedelta(seconds=60))
        assert len(worker_results) == 1
        assert worker_results[0].status == "completed"
        assert worker_results[0].processed_count == 1
        saved = store.list_records(scope, now=T0 + timedelta(seconds=60))
        assert len(saved) == 1
        assert saved[0].source_message_id == t1.queued_message_id

        # Turn 3: retrieves saved fact with source_message_id!
        async def recall_reply(attempt, lang, msgs):
            return ("Neenga Madurai la night shift paakureenga.", {"finish_reason": "STOP"})

        t3 = await orch.process_turn(
            config=kelir,
            scope=scope,
            message="Naan enga irukken? Enna shift?",
            reply_provider=recall_reply,
            now=T0 + timedelta(minutes=5),
            expected_evidence_ids=(saved[0].id,),
            queue_for_memory=False,
        )
        assert t3.outcome.delivered is True
        assert any(c.record.id == saved[0].id for c in t3.context.retrieval.candidates)
        assert "Madurai" in t3.context.assembled_prompt

        # Inspector renders clean timeline with redacted raw text and NO failure stage
        audit = []
        report = inspect_request(
            t3.trace.events,
            store,
            scope,
            record_id=saved[0].id,
            expected_evidence_ids=(saved[0].id,),
            audit_log=audit,
        )
        assert report.first_failure_stage is None
        assert "Madurai" not in report.render_text()  # raw value redacted in ordinary inspection!
        assert len(audit) == 1
        assert cost.report().user_turns_denominator == 3

    with block_network():
        asyncio.run(_run())


def test_demo_2_ownership_same_name_collision_and_delivery_gated_clarification():
    """Same display name stays separated by entity_id; ambiguous preference stays TENTATIVE
    until confirmed; CLARIFICATION_ASKED is set ONLY when delivered=True.
    """
    kelir = kelir_client_config()
    scope = Scope(tenant_id=kelir.tenant_id, user_id="u-2", profile_id="p-2", agent_id=kelir.agent_id)

    async def _run():
        orch, store, search, *_ = _make_stack(writer_fn=lambda *a, **kw: '{"schema_version":"1.0","ops":[]}')

        # Two distinct people both named "Priya" -> distinct entity_ids prevent merging
        store.apply_writer_ops(scope, [
            WriterOp(
                op=WriterOpType.ADD, kind=MemoryKind.RELATIONSHIP, value="Priya (wife) lives in Trichy",
                source_message_id="m1", original_language="ta-en", subject="priya", entity_id="person:priya-wife",
                relationship="wife", slot="city",
            ),
            WriterOp(
                op=WriterOpType.ADD, kind=MemoryKind.RELATIONSHIP, value="Priya (sister) lives in Salem",
                source_message_id="m2", original_language="ta-en", subject="priya", entity_id="person:priya-sister",
                relationship="sister", slot="city",
            ),
        ], now=T0)
        both = store.list_records(scope, now=T0)
        assert len(both) == 2

        # Ambiguous preference stays TENTATIVE / UNKNOWN
        store.apply_writer_ops(scope, [
            WriterOp(
                op=WriterOpType.ADD, kind=MemoryKind.PREFERENCE, value="Likes filter coffee",
                source_message_id="m3", original_language="ta-en", subject=None,
                ambiguity=AmbiguityState.UNKNOWN, slot="coffee_pref",
            ),
        ], now=T0)
        amb = next(r for r in store.list_records(scope, include_tentative=True, now=T0) if r.slot == "coffee_pref")
        assert amb.status == MemoryStatus.TENTATIVE
        assert amb.ambiguity == AmbiguityState.UNKNOWN

        async def ask_owner(attempt, lang, msgs):
            return ("Idhu ungalukka illa unga friend-kka?", {"finish_reason": "STOP"})

        # Failed delivery does NOT mark CLARIFICATION_ASKED!
        await orch.process_turn(
            config=kelir, scope=scope, message="Coffee pidikkum nu sonnen.",
            reply_provider=ask_owner,
            clarification_record_id=amb.id, deliver_fn=lambda d: False,
            queue_for_memory=False, now=T0 + timedelta(minutes=1),
        )
        assert store.get_record(scope, amb.id).ambiguity != AmbiguityState.CLARIFICATION_ASKED

        # Successful delivery DOES mark CLARIFICATION_ASKED!
        await orch.process_turn(
            config=kelir, scope=scope, message="Coffee pidikkum nu sonnen.",
            reply_provider=ask_owner,
            clarification_record_id=amb.id, deliver_fn=lambda d: True,
            queue_for_memory=False, now=T0 + timedelta(minutes=2),
        )
        assert store.get_record(scope, amb.id).ambiguity == AmbiguityState.CLARIFICATION_ASKED

        # Confirmation updates ONLY the intended entity
        store.confirm_record(scope, amb.id, subject="self", entity_id="self", relationship="self", now=T0 + timedelta(minutes=3))
        updated = store.get_record(scope, amb.id)
        assert updated.status == MemoryStatus.ACTIVE
        assert updated.entity_id == "self"
        # Equal timestamps sort by random record ID. Check identity, not insertion order.
        assert {rec.entity_id: store.get_record(scope, rec.id).value for rec in both} == {
            "person:priya-wife": "Priya (wife) lives in Trichy",
            "person:priya-sister": "Priya (sister) lives in Salem",
        }

    with block_network():
        asyncio.run(_run())


def test_demo_3_failure_recovery_truncation_timeout_and_worker_restart():
    """696/700 mid-word fragment is blocked & recovered without losing first_failure;
    writer timeout/malformed JSON preserves cursor & zero silent model fallback.
    """
    kelir = kelir_client_config()
    scope = Scope(tenant_id=kelir.tenant_id, user_id="u-3", profile_id="p-3", agent_id=kelir.agent_id)
    calls = {"writer": 0}

    def flaky_writer(scope, task, messages, existing):
        calls["writer"] += 1
        if calls["writer"] == 1:
            raise WriterTimeoutError("simulated timeout")
        if calls["writer"] == 2:
            return "{not valid json"
        return json.dumps({
            "schema_version": "1.0",
            "ops": [{
                "op": "add", "kind": "fact", "value": "Exam is on Friday",
                "source_message_id": messages[0]["message_id"], "original_language": "en",
                "provenance": "user_statement", "sensitivity": "normal", "ambiguity": "confirmed",
                "subject": "self", "entity_id": "self", "slot": "exam_day",
            }],
        })

    async def _run():
        orch, store, search, *_ = _make_stack(writer_fn=flaky_writer)
        attempts_seen = []

        async def truncated_then_clean(attempt, lang, msgs):
            attempts_seen.append(attempt)
            if attempt == 1:
                # u09-style mid-word cutoff at 696/700 tokens!
                return ("Unakku romba kashtama irukku puriyudhu, aana nee safe", {
                    "usage": {"total_input_tokens": 500, "total_output_tokens": 696}
                })
            return ("Puriyudhu, konjam kashtama irukku. Neenga safe-ah irukkeengala?", {"finish_reason": "STOP"})

        res = await orch.process_turn(
            config=kelir, scope=scope, message="Inniki konjam low-ah irukku.",
            reply_provider=truncated_then_clean, unresolved_safety_active=True, max_tokens=700, now=T0,
        )
        assert attempts_seen == [1, 2]
        assert res.outcome.decision.first_failure is not None
        assert res.outcome.decision.used_fallback is False
        assert "safe" in res.outcome.decision.final_text.lower()

        # Worker run 1: timeout -> cursor NEVER advances
        r1 = await orch.drain_memory(scope, now=T0 + timedelta(seconds=10))
        assert r1[0].status == "failed"
        assert store.get_cursor(scope) is None

        # Worker run 2: malformed JSON -> cursor STILL never advances
        r2 = await orch.drain_memory(scope, now=T0 + timedelta(seconds=15))
        assert r2[0].status == "failed"
        assert store.get_cursor(scope) is None

        # Worker run 3 (simulating restart): succeeds cleanly with zero loss and zero dupes!
        r3 = await orch.drain_memory(scope, now=T0 + timedelta(seconds=20))
        assert r3[0].status == "completed"
        assert len(store.list_records(scope, now=T0 + timedelta(seconds=20))) == 1

    with block_network():
        asyncio.run(_run())


def test_demo_4_privacy_chart_invalidation_and_deletion_after_rebuild():
    """Cross-tenant isolation across Kelir, AstroTamil & Generic; AstroTamil birth-time
    update invalidates old predictions; forget() scrubs data across indexes & rebuilds.
    """
    kelir = kelir_client_config()
    astro = astrotamil_client_config()
    generic = generic_client_config(default_language="en")

    sk = Scope(tenant_id=kelir.tenant_id, user_id="u-same", profile_id="p-1", agent_id=kelir.agent_id)
    sa1 = Scope(tenant_id=astro.tenant_id, user_id="u-same", profile_id="child-1", agent_id=astro.agent_id)
    sa2 = Scope(tenant_id=astro.tenant_id, user_id="u-same", profile_id="child-2", agent_id=astro.agent_id)
    sg = Scope(tenant_id=generic.tenant_id, user_id="u-same", profile_id="p-1", agent_id=generic.agent_id)

    async def _run():
        orch, store, search, *_ = _make_stack(writer_fn=lambda *a, **kw: '{"schema_version":"1.0","ops":[]}')

        # AstroTamil: protected birth record + prediction for child-1; separate child-2
        b1 = record_birth_profile(astro, sa1, store, profile_label="child-1", birth_details="1999-05-10 06:30 Madurai", source_message_id="ba1", now=T0)
        b2 = record_birth_profile(astro, sa2, store, profile_label="child-2", birth_details="2001-08-20 14:15 Chennai", source_message_id="ba2", now=T0)
        pred = record_astro_prediction(
            astro, sa1, store, prediction_text="Favorable period next month",
            birth_record_id=b1.id, source_message_id="bp1", now=T0,
        )
        assert pred.provenance == Provenance.AI_PREDICTION

        # Updated birth time invalidates old chart & prediction on child-1 only!
        inv = invalidate_birth_chart(
            astro, sa1, store,
            new_birth_details="1999-05-10 07:10 Madurai", source_message_id="ba1-fix", now=T0 + timedelta(minutes=5),
        )
        b1_new = inv["new_birth_record"]
        assert b1_new.id != b1.id
        assert pred.id in inv["invalidated_prediction_ids"]
        assert store.get_record(sa2, b2.id).status == MemoryStatus.ACTIVE

        # Generic client cannot read AstroTamil or Kelir records
        assert store.list_records(sg, now=T0 + timedelta(minutes=10)) == []
        with pytest.raises(ScopeError):
            store.get_record(sk, b1_new.id)

        # Forget Kelir record -> stays absent after rebuild_indexes() & inspector redacts!
        store.apply_writer_ops(sk, [WriterOp(
            op=WriterOpType.ADD, kind=MemoryKind.FACT, value="Secret Kelir note xyz123",
            source_message_id="km1", original_language="ta-en", subject="self", entity_id="self",
        )], now=T0)
        k_rec = store.list_records(sk, now=T0)[0]
        f_res = store.forget(sk, record_id=k_rec.id, now=T0 + timedelta(minutes=10))
        assert k_rec.id in f_res.deleted_ids
        store.rebuild_indexes(sk, now=T0 + timedelta(minutes=11))
        assert search.search(sk, "xyz123", now=T0 + timedelta(minutes=11)).candidates == ()
        rep = inspect_request([], store, sk, record_id=k_rec.id)
        assert "xyz123" not in rep.render_text()
        assert "[REDACTED:deleted]" in rep.render_text()

    with block_network():
        asyncio.run(_run())


def test_demo_5_and_6_shadow_mode_rollback_and_fault_suite():
    """Shadow mode leaves primary store untouched; rollback forces card & pauses workers;
    v3_harness fault-injection suite detects all 6+1 stage failures under block_network().
    """
    kelir = kelir_client_config()
    scope = Scope(tenant_id=kelir.tenant_id, user_id="u-5", profile_id="p-5", agent_id=kelir.agent_id)

    async def _run():
        cfg = RolloutConfig(
            enabled=True,
            default_engine="improved_anril",
            shadow_mode=True,
            allowlist_tenants=frozenset({kelir.tenant_id}),
        )
        orch, store, search, shadow_store, rollout, metrics, cost = _make_stack(
            writer_fn=lambda *a, **kw: '{"schema_version":"1.0","ops":[]}',
            rollout_config=cfg,
        )
        # Initialize empty scope state once so lazy dict allocation doesn't alter hash
        assert store.list_records(scope, now=T0) == []
        before_snap = snapshot_store_state(store)

        async def greet(attempt, lang, msgs):
            return ("Vanakkam!", {"finish_reason": "STOP"})

        res = await orch.process_turn(
            config=kelir, scope=scope, message="Vanakkam, shadow test.",
            reply_provider=greet, queue_for_memory=False, now=T0,
        )
        after_snap = snapshot_store_state(store)
        assert before_snap == after_snap  # zero primary mutations!
        assert store.list_records(scope, now=T0) == []
        assert res.shadow_result is not None
        assert res.shadow_result.real_sends == 0
        assert res.shadow_result.primary_queue_jobs_added == 0

        # Emergency rollback flips immediately to legacy "card" and pauses workers!
        rollout.rollback_to_legacy("safety_drill")
        assert rollout.select_engine(scope) == "card"
        assert await orch.drain_memory(scope, now=T0) == []

        # Default adapter resolution with flag_enabled=False returns "card"
        assert resolve_engine_adapter("improved_anril", flag_enabled=False).capabilities.name == "card"
        assert isinstance(resolve_engine_adapter("improved_anril", flag_enabled=True), ImprovedAnrilAdapter)

        # Eval harness fault-injection suite passes all 6+1 stages + control offline
        fault_report = await run_fault_injection_suite()
        assert fault_report["control"]["passed"] is True
        assert fault_report["all_detected"] is True

    with block_network():
        asyncio.run(_run())
