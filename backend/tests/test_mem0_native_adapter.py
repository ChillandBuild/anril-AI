"""Offline tests for Workstream B: Mem0NativeCommonAdapter, SharedPreferenceLayer,
deterministic zero-LLM classifier, and Paths A/B/C non-degradation harness.

Runs strictly offline (₹0, network blocked, MEM0_TELEMETRY=false).
"""

from __future__ import annotations

import os
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from app.companion.memory_v3.contracts import Scope, ScopeError
from app.companion.memory_v3.native_adapter import (
    CommonMemoryView,
    Mem0NativeCommonAdapter,
    Mem0NativeEngineProtocol,
    NativeMemoryView,
    ReplyContextBlock,
    SharedPreferenceLayer,
    classify_deterministic,
    detect_future_plan,
    privacy_permissions_for_mode,
)
from evals.companion_memory.mem0_non_degradation import (
    DeterministicMem0NativeStub,
    assert_all_invariants,
    run_comparison,
)
from evals.companion_memory.v3_harness import block_network

os.environ["MEM0_TELEMETRY"] = "false"


def _scope(
    tenant: str = "t-alpha",
    user: str = "u1",
    profile: str = "p1",
    agent: str = "a1",
    namespace: str = "ns-test",
) -> Scope:
    return Scope(
        tenant_id=tenant,
        user_id=user,
        profile_id=profile,
        agent_id=agent,
        namespace=namespace,
    )


def test_protocol_conformance_and_frozen_layers():
    stub = DeterministicMem0NativeStub()
    assert isinstance(stub, Mem0NativeEngineProtocol)

    nv = NativeMemoryView(native_id="m1", text="raw text", score=0.8, rank=0)
    cv = CommonMemoryView(native_id="m1", scope=_scope(), text="raw text")
    rc = ReplyContextBlock(
        memory_lines=("raw text",),
        active_preferences=(),
        context_text="Memories:\n- raw text",
        token_estimate=5,
        native_ids=("m1",),
    )
    with pytest.raises(FrozenInstanceError):
        nv.text = "changed"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        cv.text = "changed"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        rc.context_text = "changed"  # type: ignore[misc]


def test_all_11_adapter_operations_end_to_end():
    with block_network():
        scope = _scope()
        stub = DeterministicMem0NativeStub()
        adapter = Mem0NativeCommonAdapter(
            stub, enable_classification=True, privacy_mode="B"
        )

        # 1. ingest_messages
        ing = adapter.ingest_messages(
            scope,
            [{"role": "user", "content": "I work at Zoho in Chennai"}],
            metadata={"channel": "whatsapp"},
            expiration_date="2027-01-01T00:00:00Z",
            companion_metadata={"derived_tag": "career"},
        )
        assert len(ing["native_ids"]) == 1
        mid = ing["native_ids"][0]
        assert ing["outgoing_reminder_created"] is False

        # 2. search
        stub.reset_counters()
        found = adapter.search(scope, "Zoho Chennai", top_k=5)
        assert len(found) == 1
        assert found[0].native_id == mid
        assert found[0].text == "I work at Zoho in Chennai"
        assert found[0].rank == 0
        assert found[0].categories == ("semantic",)
        assert found[0].classification_status == "classified"
        assert found[0].native_metadata == {"channel": "whatsapp"}
        assert found[0].companion_metadata == {"derived_tag": "career"}
        assert found[0].privacy_permissions["owner_visible"] is False
        assert stub.llm_calls == 0
        assert stub.embedding_calls == 1  # only engine's own query embed
        assert stub.storage_writes == 0

        # 3. get_memory
        got = adapter.get_memory(scope, mid)
        assert got is not None
        assert got.native_id == mid
        assert got.text == "I work at Zoho in Chennai"
        assert got.expires_at == "2027-01-01T00:00:00Z"
        assert adapter.get_memory(scope, "does-not-exist") is None

        # 4. list_memories
        listed = adapter.list_memories(scope)
        assert [m.native_id for m in listed] == [mid]

        # 5. update_memory (invalidates companion metadata when text edits)
        upd = adapter.update_memory(
            scope, mid, text="I work at Freshworks in Bengaluru"
        )
        assert upd["companion_metadata_invalidated"] is True
        assert adapter.get_companion_metadata(scope, mid) is None
        after_upd = adapter.get_memory(scope, mid)
        assert after_upd is not None
        assert after_upd.text == "I work at Freshworks in Bengaluru"
        assert after_upd.companion_metadata is None

        # 10. inspect_memory (before delete)
        insp = adapter.inspect_memory(scope, mid)
        assert insp is not None
        assert insp["native"]["native_id"] == mid
        assert insp["common"]["text"] == "I work at Freshworks in Bengaluru"
        assert len(insp["history"]) == 2
        assert insp["classification_enabled"] is True

        # 9. export_memories
        exp = adapter.export_memories(scope)
        assert exp["count"] == 1
        assert exp["memories"][0]["native_id"] == mid
        assert exp["privacy_mode"] == "B"
        assert exp["privacy_permissions"]["owner_visible"] is False

        # 11. get_capabilities
        caps = adapter.get_capabilities()
        assert caps["adapter"] == "mem0_native_common_adapter"
        assert caps["native_capabilities"]["name"] == "mem0_native_stub"
        assert caps["classification_enabled"] is True
        assert caps["extra_llm_calls"] == 0
        assert caps["extra_embedding_calls"] == 0
        assert caps["auto_reminders_from_future_plans"] is False

        # 6. delete_memory
        adapter.set_companion_metadata(scope, mid, {"stale": True})
        deleted = adapter.delete_memory(scope, mid)
        assert deleted["companion_metadata_invalidated"] is True
        assert adapter.get_memory(scope, mid) is None
        assert adapter.inspect_memory(scope, mid) is None

        # 8. forget_profile & 7. forget_user (tested in isolation test below too)
        s_p1 = _scope(profile="p1")
        s_p2 = _scope(profile="p2")
        adapter.ingest_messages(s_p1, [{"role": "user", "content": "profile one fact"}])
        adapter.ingest_messages(s_p2, [{"role": "user", "content": "profile two fact"}])
        fp = adapter.forget_profile(s_p1)
        assert fp["scope_level"] == "profile"
        assert len(adapter.list_memories(s_p1)) == 0
        assert len(adapter.list_memories(s_p2)) == 1
        fu = adapter.forget_user(s_p2)
        assert fu["scope_level"] == "user"
        assert len(adapter.list_memories(s_p2)) == 0


def test_tanglish_preference_obeyed_even_when_mem0_search_returns_empty():
    """'Inimey enna sir nu koopidadha' MUST appear in active_preferences even if Mem0 returns []."""

    class _EmptySearchStub(DeterministicMem0NativeStub):
        def add_messages(self, scope, messages, *, metadata=None, expiration_date=None):
            # Simulate Mem0 silently dropping / not indexing the preference message
            return {"results": []}

        def search(self, scope, query, *, top_k=20, threshold=0.0, filters=None, explain=True, show_expired=False):
            return []

    with block_network():
        scope = _scope()
        adapter = Mem0NativeCommonAdapter(_EmptySearchStub(), enable_classification=False)
        for text in (
            "Inimey enna sir nu koopidadha",
            "don't call me sir",
            "reply in Tamil",
            "bullet points only",
            "don't send voice notes at office",
        ):
            res = adapter.ingest_messages(scope, [{"role": "user", "content": text}])
            assert res["outgoing_reminder_created"] is False

        ctx = adapter.retrieve_context(scope, "anything unrelated")
        assert ctx.memory_lines == ()
        assert ctx.native_ids == ()
        joined = " | ".join(ctx.active_preferences).lower()
        assert "sir" in joined
        assert "koopidadha" in joined
        assert "tamil" in joined
        assert "bullet points" in joined
        assert "voice notes" in joined
        assert "office" in joined
        assert "Active Preferences:" in ctx.context_text


def test_future_plan_creates_zero_outgoing_reminders():
    with block_network():
        scope = _scope()
        stub = DeterministicMem0NativeStub()
        adapter = Mem0NativeCommonAdapter(stub, enable_classification=True)

        plan = detect_future_plan("tomorrow dentist appointment")
        assert plan["is_future_plan"] is True
        assert plan["outgoing_reminder_created"] is False

        res = adapter.ingest_messages(
            scope,
            [{"role": "user", "content": "tomorrow dentist appointment"}],
        )
        assert res["future_plan_detected"] is True
        assert res["outgoing_reminder_created"] is False
        assert res["views"][0].categories == ("episodic",)
        assert res["preferences_captured"] == []


def test_classification_disabled_unclassified_unknown_multilabel_zero_rejection():
    with block_network():
        # Unit checks on classify_deterministic
        assert classify_deterministic("I work at Zoho") == (("semantic",), "classified")
        assert classify_deterministic("tomorrow dentist appointment") == (
            ("episodic",),
            "classified",
        )
        assert classify_deterministic("Inimey enna sir nu koopidadha") == (
            ("procedural",),
            "classified",
        )
        assert classify_deterministic(
            "I work at Zoho and tomorrow I have a dentist appointment"
        ) == (("semantic", "episodic"), "classified")
        assert classify_deterministic("X-42 blue lantern delta") == ((), "unclassified")
        assert classify_deterministic("...") == ((), "unknown")
        assert classify_deterministic("") == ((), "unknown")

        # Integration: neither disabled nor enabled drops any item or alters order/score
        scope = _scope()
        preloaded = [
            (scope, {"id": "u1", "memory": "X-42 blue lantern delta", "metadata": {}, "_stub_score": 0.99}),
            (scope, {"id": "u2", "memory": "...", "metadata": {}, "_stub_score": 0.88}),
            (scope, {"id": "u3", "memory": "I work at Zoho and tomorrow dentist appointment", "metadata": {}, "_stub_score": 0.77}),
        ]
        stub_off = DeterministicMem0NativeStub(preloaded=preloaded)
        stub_on = DeterministicMem0NativeStub(preloaded=preloaded)
        ad_off = Mem0NativeCommonAdapter(stub_off, enable_classification=False)
        ad_on = Mem0NativeCommonAdapter(stub_on, enable_classification=True)

        stub_off.reset_counters()
        stub_on.reset_counters()
        res_off = ad_off.search(scope, "anything")
        res_on = ad_on.search(scope, "anything")

        assert [r.native_id for r in res_off] == ["u1", "u2", "u3"]
        assert [r.native_id for r in res_on] == ["u1", "u2", "u3"]
        assert [r.score for r in res_off] == [0.99, 0.88, 0.77]
        assert [r.score for r in res_on] == [0.99, 0.88, 0.77]
        assert all(r.classification_status == "disabled" and r.categories == () for r in res_off)
        assert res_on[0].classification_status == "unclassified"
        assert res_on[1].classification_status == "unknown"
        assert res_on[2].categories == ("semantic", "episodic")
        assert stub_off.llm_calls == 0
        assert stub_on.llm_calls == 0


def test_companion_metadata_and_linked_prefs_invalidated_on_update_and_delete():
    with block_network():
        scope = _scope()
        stub = DeterministicMem0NativeStub()
        adapter = Mem0NativeCommonAdapter(stub)

        res = adapter.ingest_messages(
            scope,
            [{"role": "user", "content": "don't call me sir"}],
            companion_metadata={"confidence": 0.91, "tag": "vip"},
        )
        mid = res["native_ids"][0]
        assert adapter.get_companion_metadata(scope, mid) == {"confidence": 0.91, "tag": "vip"}
        assert any("sir" in p.lower() for p in adapter.preferences.get_active_directives(scope))

        # Text edit clears old companion metadata AND replaces old linked preference
        upd = adapter.update_memory(scope, mid, text="please reply in Tamil")
        assert upd["companion_metadata_invalidated"] is True
        assert upd["preferences_removed"] == 1
        assert adapter.get_companion_metadata(scope, mid) is None
        directives = " ".join(adapter.preferences.get_active_directives(scope)).lower()
        assert "sir" not in directives
        assert "tamil" in directives

        # Re-attach companion metadata, then delete -> both cleared
        adapter.set_companion_metadata(scope, mid, {"tag": "new"})
        dele = adapter.delete_memory(scope, mid)
        assert dele["companion_metadata_invalidated"] is True
        assert dele["preferences_removed"] == 1
        assert adapter.get_companion_metadata(scope, mid) is None
        assert adapter.preferences.get_active_directives(scope) == ()


def test_cross_scope_isolation_and_forget_semantics():
    with block_network():
        s_t1_u1_p1 = _scope(tenant="t1", user="u1", profile="p1", agent="a1")
        s_t1_u1_p2 = _scope(tenant="t1", user="u1", profile="p2", agent="a1")
        s_t1_u1_p1_a2 = _scope(tenant="t1", user="u1", profile="p1", agent="a2")
        s_t1_u2_p1 = _scope(tenant="t1", user="u2", profile="p1", agent="a1")
        s_t2_u1_p1 = _scope(tenant="t2", user="u1", profile="p1", agent="a1")

        adapter = Mem0NativeCommonAdapter(DeterministicMem0NativeStub())
        for sc, label in (
            (s_t1_u1_p1, "t1-u1-p1-a1 don't call me sir"),
            (s_t1_u1_p2, "t1-u1-p2-a1 reply in Tamil"),
            (s_t1_u1_p1_a2, "t1-u1-p1-a2 bullet points only"),
            (s_t1_u2_p1, "t1-u2-p1-a1 no voice notes"),
            (s_t2_u1_p1, "t2-u1-p1-a1 don't call me sir"),
        ):
            adapter.ingest_messages(sc, [{"role": "user", "content": label}], companion_metadata={"k": label})

        # Each scope sees only its own memory and preferences
        assert [m.text for m in adapter.list_memories(s_t1_u1_p1)] == ["t1-u1-p1-a1 don't call me sir"]
        assert [m.text for m in adapter.list_memories(s_t2_u1_p1)] == ["t2-u1-p1-a1 don't call me sir"]

        # forget_profile deletes ONLY s_t1_u1_p1
        adapter.forget_profile(s_t1_u1_p1)
        assert adapter.list_memories(s_t1_u1_p1) == []
        assert adapter.preferences.get_active_directives(s_t1_u1_p1) == ()
        assert len(adapter.list_memories(s_t1_u1_p2)) == 1
        assert len(adapter.list_memories(s_t1_u1_p1_a2)) == 1
        assert len(adapter.list_memories(s_t1_u2_p1)) == 1
        assert len(adapter.list_memories(s_t2_u1_p1)) == 1

        # forget_user deletes all remaining profiles/agents for (t1, u1) ONLY
        adapter.forget_user(s_t1_u1_p2)
        assert adapter.list_memories(s_t1_u1_p2) == []
        assert adapter.list_memories(s_t1_u1_p1_a2) == []
        assert adapter.preferences.get_active_directives(s_t1_u1_p2) == ()
        assert adapter.preferences.get_active_directives(s_t1_u1_p1_a2) == ()
        # Other user in same tenant and same user_id in other tenant stay untouched
        assert len(adapter.list_memories(s_t1_u2_p1)) == 1
        assert len(adapter.list_memories(s_t2_u1_p1)) == 1
        assert len(adapter.preferences.get_active_directives(s_t1_u2_p1)) == 1
        assert len(adapter.preferences.get_active_directives(s_t2_u1_p1)) == 1


def test_zero_invented_metadata_and_privacy_modes():
    assert privacy_permissions_for_mode("A")["owner_visible"] is True
    assert privacy_permissions_for_mode("B")["owner_visible"] is False
    assert privacy_permissions_for_mode(None) is None
    with pytest.raises(ValueError):
        privacy_permissions_for_mode("Z")

    with block_network():
        scope = _scope()
        raw = {"id": "raw-1", "memory": "plain fact", "metadata": {}}
        stub = DeterministicMem0NativeStub(preloaded=[(scope, raw)])
        adapter = Mem0NativeCommonAdapter(stub, privacy_mode=None)
        view = adapter.get_memory(scope, "raw-1")
        assert view is not None
        assert view.source_evidence is None
        assert view.observed_at is None
        assert view.expires_at is None
        assert view.privacy_permissions is None
        assert view.history_ref is None
        assert view.companion_metadata is None
        assert view.native_metadata == {}

        ad_a = Mem0NativeCommonAdapter(stub, privacy_mode="A")
        view_a = ad_a.get_memory(scope, "raw-1")
        assert view_a is not None
        assert view_a.privacy_permissions is not None
        assert view_a.privacy_permissions["owner_visible"] is True

        with pytest.raises(ScopeError):
            adapter.list_memories("not-a-scope")  # type: ignore[arg-type]


def test_shared_preference_layer_optional_sqlite_persistence(tmp_path: Path):
    db_path = tmp_path / "prefs.sqlite"
    scope = _scope()
    other = _scope(profile="p2")

    layer1 = SharedPreferenceLayer(sqlite_path=db_path)
    layer1.capture_from_text(scope, "Inimey enna sir nu koopidadha", native_id="m1")
    layer1.capture_from_text(other, "reply in Tamil", native_id="m2")

    layer2 = SharedPreferenceLayer(sqlite_path=db_path)
    assert any("sir" in d.lower() for d in layer2.get_active_directives(scope))
    assert any("tamil" in d.lower() for d in layer2.get_active_directives(other))
    assert layer2.forget_profile(scope) == 1

    layer3 = SharedPreferenceLayer(sqlite_path=db_path)
    assert layer3.get_active_directives(scope) == ()
    assert len(layer3.get_active_directives(other)) == 1


def test_paths_a_b_c_non_degradation_harness():
    with block_network():
        report = run_comparison()
        assert_all_invariants(report)
        assert report["all_invariants_passed"] is True

        # Spot-check all 13 metrics present on both B and C
        required_metrics = {
            "stored_record_count",
            "native_ids",
            "original_text_exact_match",
            "metadata_preservation",
            "search_result_identity",
            "ranking_order",
            "relevance_scores",
            "unclassified_retention",
            "extra_model_calls",
            "extra_embedding_calls",
            "extra_storage_ops",
            "processing_overhead_ms",
            "context_token_overhead",
        }
        for key in (
            "path_a_native_baseline",
            "path_b_adapter_no_classification",
            "path_c_adapter_deterministic_classification",
        ):
            assert required_metrics.issubset(report[key].keys())

        # Check multi-label classification in Path C specifically
        c_summary = report["path_c_adapter_deterministic_classification"]["categories_summary"]
        assert c_summary["n-001"]["categories"] == ["semantic"]
        assert c_summary["n-002"]["categories"] == ["procedural"]
        assert c_summary["n-003"]["categories"] == ["episodic"]
        assert c_summary["n-004"]["categories"] == ["semantic", "procedural"]
        assert c_summary["n-005"]["status"] == "unclassified"
        assert c_summary["n-006"]["status"] == "unknown"
