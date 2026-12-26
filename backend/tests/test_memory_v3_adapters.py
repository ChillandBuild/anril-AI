"""Offline contract, isolation, routing, and honesty tests for memory_v3 Workstream C."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from app.companion.memory_v3.adapters import (
    ENGINE_COMPATIBILITY_MATRIX,
    AdapterRegistry,
    CardEngineAdapter,
    ImprovedAnrilAdapter,
    Mem0OfflineAdapter,
    resolve_engine_adapter,
)
from app.companion.memory_v3.contracts import (
    AmbiguityState,
    CostSource,
    EngineAdapter,
    MemoryKind,
    MemoryRecord,
    MemoryStatus,
    ProviderUnavailableError,
    Provenance,
    Scope,
    ScopeError,
    Sensitivity,
    UnsupportedFeatureError,
    ValidationFailureError,
    WriterTask,
)
from app.companion.memory_v3.writers import (
    WRITER_COMPATIBILITY_MATRIX,
    DeepSeekFlashWriterAdapter,
    GeminiWriterAdapter,
    ModelCostRates,
    QwenFlashWriterAdapter,
    QwenPlusWriterAdapter,
    RecordedWriterResponse,
    WriterRateLimitError,
    WriterRouter,
    WriterTimeoutError,
    validate_writer_payload,
)

ENGINE_NAMES = ("card", "improved_anril", "mem0")
T0 = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)


def _scope(
    tenant: str = "tenant_a",
    user: str = "user_1",
    profile: str = "prof_1",
    agent: str = "agent_1",
    namespace: str = "default",
) -> Scope:
    return Scope(
        tenant_id=tenant,
        user_id=user,
        profile_id=profile,
        agent_id=agent,
        conversation_id="conv_1",
        namespace=namespace,
    )


def _record(
    scope: Scope,
    value: str,
    *,
    kind: MemoryKind = MemoryKind.FACT,
    source_message_id: str = "msg_1",
    subject: str | None = "self",
    entity_id: str | None = "ent_self",
    slot: str | None = "home_city",
    status: MemoryStatus = MemoryStatus.ACTIVE,
    ambiguity: AmbiguityState = AmbiguityState.CONFIRMED,
    observed_at: datetime = T0,
    expires_at: datetime | None = None,
) -> MemoryRecord:
    return MemoryRecord(
        scope=scope,
        kind=kind,
        value=value,
        source_message_id=source_message_id,
        original_language="en",
        observed_at=observed_at,
        subject=subject,
        entity_id=entity_id,
        slot=slot,
        status=status,
        ambiguity=ambiguity,
        provenance=Provenance.USER_STATEMENT,
        sensitivity=Sensitivity.NORMAL,
        expires_at=expires_at,
    )


def _make_adapter(name: str) -> EngineAdapter:
    if name == "card":
        return CardEngineAdapter()
    if name == "improved_anril":
        return ImprovedAnrilAdapter()
    if name == "mem0":
        return Mem0OfflineAdapter()
    raise ValueError(name)


def _valid_writer_payload(
    scope: Scope,
    task: WriterTask,
    *,
    source_message_id: str = "m1",
    value: str = "Lives in Chennai",
    op: str = "add",
    kind: str = "fact",
    ambiguity: str = "confirmed",
    extra_op: dict[str, Any] | None = None,
) -> dict[str, Any]:
    op_dict: dict[str, Any] = {
        "op": op,
        "kind": kind,
        "value": value,
        "source_message_id": source_message_id,
        "original_language": "en",
        "subject": "self",
        "slot": "home_city",
        "provenance": "user_statement",
        "sensitivity": "normal",
        "ambiguity": ambiguity,
        "importance": 0.8,
    }
    if extra_op:
        op_dict.update(extra_op)
    return {
        "schema_version": "1.0",
        "scope": scope.to_safe_dict(),
        "task": task.value,
        "ops": [op_dict],
    }


# ---------------------------------------------------------------------------
# 1. Shared EngineAdapter Contract Suite (run identically on all 4 engines)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("engine_name", ENGINE_NAMES)
async def test_shared_contract_save_retrieve_update_forget_explain(engine_name: str) -> None:
    adapter = _make_adapter(engine_name)
    assert isinstance(adapter, EngineAdapter)
    scope = _scope()

    # Empty result on fresh scope
    empty = await adapter.retrieve(scope, "Chennai", now=T0)
    assert not empty.had_hits
    assert empty.candidates == ()
    assert empty.empty_reason == "no_records"

    # Save + retrieve + preserve recent_unsaved
    rec = _record(scope, "Lives in Chennai", source_message_id="msg_10")
    saved = await adapter.save(scope, rec, now=T0)
    assert saved.id == rec.id

    hit = await adapter.retrieve(
        scope,
        "Chennai",
        now=T0,
        recent_unsaved=[{"role": "user", "content": "Hello", "message_id": "msg_99"}],
    )
    assert hit.had_hits
    assert any(c.record.id == saved.id for c in hit.candidates)
    assert "Chennai" in hit.context_text
    assert "msg_99" in hit.context_text

    # Non-matching query returns empty result
    miss = await adapter.retrieve(scope, "zzzzunmatchedtoken", now=T0)
    assert not miss.had_hits
    assert miss.empty_reason == "no_matching_candidates"

    # Explain before forget
    explained_before = await adapter.explain(scope, saved.id)
    assert explained_before["found"] is True
    assert explained_before["value"] == "Lives in Chennai"
    assert explained_before["is_tombstoned"] is False

    # Update value
    updated = await adapter.update(
        scope,
        saved.id,
        new_value="Lives in Madurai",
        now=T0 + timedelta(minutes=5),
    )
    assert updated.value == "Lives in Madurai"

    old_query = await adapter.retrieve(scope, "Chennai", now=T0 + timedelta(minutes=6))
    assert all("Chennai" not in c.record.value for c in old_query.candidates)
    new_query = await adapter.retrieve(scope, "Madurai", now=T0 + timedelta(minutes=6))
    assert new_query.had_hits
    assert any(c.record.value == "Lives in Madurai" for c in new_query.candidates)

    # Forget single record: scrubbed from retrieve AND explain
    forget_res = await adapter.forget(scope, record_id=updated.id, now=T0 + timedelta(minutes=10))
    assert updated.id in forget_res.deleted_ids
    assert forget_res.tombstone_token >= 1

    after_forget = await adapter.retrieve(scope, "Madurai", now=T0 + timedelta(minutes=11))
    assert all(c.record.id != updated.id for c in after_forget.candidates)

    explained_after = await adapter.explain(scope, updated.id)
    assert explained_after["is_tombstoned"] is True
    assert explained_after["redacted"] is True
    assert explained_after["value"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("engine_name", ENGINE_NAMES)
async def test_shared_contract_forget_all_for_scope(engine_name: str) -> None:
    adapter = _make_adapter(engine_name)
    scope = _scope()
    r1 = await adapter.save(scope, _record(scope, "Loves filter coffee", slot="drink"), now=T0)
    r2 = await adapter.save(
        scope,
        _record(scope, "Summary about coffee", kind=MemoryKind.SUMMARY, slot=None),
        now=T0,
    )

    res = await adapter.forget(scope, all_for_scope=True, now=T0 + timedelta(minutes=1))
    assert r1.id in res.deleted_ids
    assert r2.id in res.deleted_ids
    assert res.purged_summaries >= 1

    hit = await adapter.retrieve(scope, "coffee", now=T0 + timedelta(minutes=2))
    assert not hit.had_hits


@pytest.mark.asyncio
@pytest.mark.parametrize("engine_name", ENGINE_NAMES)
async def test_shared_contract_scope_validation_and_cross_tenant_isolation(engine_name: str) -> None:
    adapter = _make_adapter(engine_name)
    scope_a = _scope(tenant="tenant_a")
    scope_b = _scope(tenant="tenant_b")

    # Conflicting scope on save rejected
    with pytest.raises(ScopeError):
        await adapter.save(scope_a, _record(scope_b, "Secret tenant B note"), now=T0)

    # Cross-tenant isolation
    saved_a = await adapter.save(scope_a, _record(scope_a, "Tenant A private orchid"), now=T0)
    hit_b = await adapter.retrieve(scope_b, "orchid", now=T0)
    assert not hit_b.had_hits
    assert hit_b.empty_reason == "no_records"

    with pytest.raises(ScopeError):
        await adapter.explain(scope_b, saved_a.id)

    with pytest.raises(ScopeError):
        await adapter.forget(scope_b, record_id=saved_a.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("engine_name", ENGINE_NAMES)
async def test_shared_contract_unsupported_feature_reporting(engine_name: str) -> None:
    adapter = _make_adapter(engine_name)
    caps = adapter.capabilities
    expected = ENGINE_COMPATIBILITY_MATRIX[engine_name]

    assert caps.implementation_status == expected["implementation_status"]
    assert caps.verification_status == expected["verification_status"]

    reported = adapter.unsupported_features()
    for feature, attr in (
        ("hybrid_search", "supports_hybrid_search"),
        ("corrections", "supports_corrections"),
        ("conflict_tracking", "supports_conflict_tracking"),
        ("entity_ids", "supports_entity_ids"),
        ("expiry", "supports_expiry"),
    ):
        assert getattr(caps, attr) == expected["capabilities"][attr]
        if getattr(caps, attr):
            assert feature not in reported
            adapter.assert_supported(feature)
        else:
            assert feature in reported
            with pytest.raises(UnsupportedFeatureError):
                adapter.assert_supported(feature)


# ---------------------------------------------------------------------------
# 2. Strict Cross-Adapter Isolation Under Identical Scope
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_strict_adapter_isolation_identical_scope() -> None:
    shared_scope = _scope(tenant="same_t", user="same_u", profile="same_p", agent="same_a")
    adapters = {name: _make_adapter(name) for name in ENGINE_NAMES}

    rec = _record(shared_scope, "Unique card mango festival secret")
    await adapters["card"].save(shared_scope, rec, now=T0)

    assert (await adapters["card"].retrieve(shared_scope, "mango", now=T0)).had_hits
    for other_name in ("improved_anril", "mem0"):
        other_hit = await adapters[other_name].retrieve(shared_scope, "mango", now=T0)
        assert not other_hit.had_hits, f"Leakage detected into {other_name}!"
        assert (await adapters[other_name].explain(shared_scope, rec.id))["found"] is False


# ---------------------------------------------------------------------------
# 3. Config-Driven Switching, Flag-Off Preservation & Rollback
# ---------------------------------------------------------------------------


def test_config_driven_switching_flag_off_and_rollback() -> None:
    reg = AdapterRegistry(active_engine="card", flag_enabled=False)

    # Flag off returns legacy card without mutating registry
    a_default = resolve_engine_adapter(flag_enabled=False, registry=reg)
    assert isinstance(a_default, CardEngineAdapter)
    a_flag_off_req = resolve_engine_adapter("improved_anril", flag_enabled=False, registry=reg)
    assert isinstance(a_flag_off_req, CardEngineAdapter)
    assert reg.active_engine == "card"
    assert reg.flag_enabled is False

    # Unknown name raises without mutating registry (both flag off and flag on)
    with pytest.raises(ProviderUnavailableError):
        resolve_engine_adapter("does_not_exist", flag_enabled=False, registry=reg)
    with pytest.raises(ProviderUnavailableError):
        resolve_engine_adapter("does_not_exist", flag_enabled=True, registry=reg)
    assert reg.active_engine == "card"
    assert reg.flag_enabled is False

    # Config-driven switch forward and clean rollback
    prev = reg.switch_engine("improved_anril", flag_enabled=True)
    assert prev == "card"
    assert isinstance(reg.resolve(), ImprovedAnrilAdapter)

    prev2 = reg.switch_engine("mem0", flag_enabled=True)
    assert prev2 == "improved_anril"
    assert isinstance(reg.resolve(), Mem0OfflineAdapter)

    prev3 = reg.rollback_to_legacy()
    assert prev3 == "mem0"
    assert reg.flag_enabled is False
    assert isinstance(reg.resolve(), CardEngineAdapter)


# ---------------------------------------------------------------------------
# 4. Mem0 Offline Guard, ImprovedAnril Integration
# ---------------------------------------------------------------------------


def test_mem0_offline_stub_blocks_live_and_never_imports_sdk(monkeypatch) -> None:
    # Other tests run the real adapter. Track imports by the stub even with a warm module cache.
    import builtins
    original = builtins.__import__

    def guarded(name, *args, **kwargs):
        assert name.split(".")[0] != "mem0"
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded)
    before = sys.modules.get("mem0")
    adapter = Mem0OfflineAdapter()
    assert adapter.capabilities.implementation_status == "stub"
    assert adapter.capabilities.verification_status == "unverified_live"
    assert "openai_embeddings" in adapter.DISABLED_DEFAULTS
    assert "auto_telemetry" in adapter.DISABLED_DEFAULTS
    assert sys.modules.get("mem0") is before

    with pytest.raises(ProviderUnavailableError):
        adapter.require_live_client()
    with pytest.raises(ProviderUnavailableError):
        Mem0OfflineAdapter(config={"live_mode": True})


@pytest.mark.asyncio
async def test_improved_anril_worker_and_expiry_integration() -> None:
    scope = _scope()
    qwen = QwenFlashWriterAdapter(
        model_id="qwen-flash-test-1",
        responses=[
            RecordedWriterResponse(
                payload=_valid_writer_payload(
                    scope,
                    WriterTask.EXTRACTION,
                    source_message_id="m_worker_1",
                    value="Daughter studies in Coimbatore",
                    extra_op={"subject": "daughter:e2", "entity_id": "e2", "slot": "study_city"},
                ),
                input_tokens=120,
                output_tokens=60,
            )
        ],
    )
    adapter = ImprovedAnrilAdapter(writer=qwen)
    adapter.store.append_message(
        scope,
        "My daughter studies in Coimbatore",
        message_id="m_worker_1",
        created_at=T0,
    )
    batch_res = await adapter.run_worker_once(scope, now=T0)
    assert batch_res.status == "completed"
    assert batch_res.applied_records == 1

    # Tamil/Tanglish concept bridge works via Wave 1 HybridMemorySearch
    hit = await adapter.retrieve(scope, "magal", now=T0)
    assert hit.had_hits
    assert "Coimbatore" in hit.context_text

    # Expiry respected
    temp = _record(
        scope,
        "Temporary reminder",
        slot="temp_note",
        expires_at=T0 + timedelta(minutes=10),
    )
    await adapter.save(scope, temp, now=T0)
    assert (await adapter.retrieve(scope, "Temporary", now=T0 + timedelta(minutes=5))).had_hits
    assert not (await adapter.retrieve(scope, "Temporary", now=T0 + timedelta(minutes=11))).had_hits


# ---------------------------------------------------------------------------
# 5. Writer Adapters, Strict Validator, Per-Task Router & Failure Handling
# ---------------------------------------------------------------------------


def test_validate_writer_payload_rejects_invalid_inputs() -> None:
    scope = _scope()
    good = _valid_writer_payload(scope, WriterTask.EXTRACTION, source_message_id="m1")
    ops = validate_writer_payload(
        json.dumps(good),
        scope=scope,
        writer_name="qwen_flash",
        model_id="m",
        task=WriterTask.EXTRACTION,
        valid_message_ids={"m1"},
    )
    assert len(ops) == 1
    assert ops[0].source_message_id == "m1"

    # Malformed JSON
    with pytest.raises(ValidationFailureError):
        validate_writer_payload(
            "{not valid json",
            scope=scope,
            writer_name="qwen_flash",
            model_id="m",
            task=WriterTask.EXTRACTION,
            valid_message_ids={"m1"},
        )

    # Bad schema_version
    bad_ver = dict(good, schema_version="9.9")
    with pytest.raises(ValidationFailureError):
        validate_writer_payload(
            bad_ver, scope=scope, writer_name="w", model_id="m", task=WriterTask.EXTRACTION
        )

    # Conflicting scope
    other_scope = _scope(tenant="tenant_other")
    bad_scope = dict(good, scope=other_scope.to_safe_dict())
    with pytest.raises(ValidationFailureError):
        validate_writer_payload(
            bad_scope, scope=scope, writer_name="w", model_id="m", task=WriterTask.EXTRACTION
        )

    # Unknown source_message_id not in batch
    with pytest.raises(ValidationFailureError):
        validate_writer_payload(
            good,
            scope=scope,
            writer_name="w",
            model_id="m",
            task=WriterTask.EXTRACTION,
            valid_message_ids={"different_msg"},
        )

    # Empty source_message_id
    empty_src = _valid_writer_payload(scope, WriterTask.EXTRACTION, source_message_id="   ")
    with pytest.raises(ValidationFailureError):
        validate_writer_payload(
            empty_src, scope=scope, writer_name="w", model_id="m", task=WriterTask.EXTRACTION
        )

    # Premature clarification_asked blocked
    bad_amb = _valid_writer_payload(
        scope, WriterTask.EXTRACTION, ambiguity="clarification_asked"
    )
    with pytest.raises(ValidationFailureError):
        validate_writer_payload(
            bad_amb, scope=scope, writer_name="w", model_id="m", task=WriterTask.EXTRACTION
        )

    # Missing required field
    missing = _valid_writer_payload(scope, WriterTask.EXTRACTION)
    del missing["ops"][0]["provenance"]
    with pytest.raises(ValidationFailureError):
        validate_writer_payload(
            missing, scope=scope, writer_name="w", model_id="m", task=WriterTask.EXTRACTION
        )

    # Out-of-range importance
    bad_imp = _valid_writer_payload(scope, WriterTask.EXTRACTION, extra_op={"importance": 1.5})
    with pytest.raises(ValidationFailureError):
        validate_writer_payload(
            bad_imp, scope=scope, writer_name="w", model_id="m", task=WriterTask.EXTRACTION
        )


@pytest.mark.asyncio
async def test_writer_adapters_per_task_routing_and_reply_separation() -> None:
    scope = _scope()
    rates = ModelCostRates(input_inr_per_1m=10.0, output_inr_per_1m=20.0, embedding_inr_per_1m=1.0)

    gemini = GeminiWriterAdapter(
        model_id="gemini-writer-exact-v1",
        responses=[
            RecordedWriterResponse(
                payload=_valid_writer_payload(scope, WriterTask.EVALUATION, value="Eval ok"),
                input_tokens=100,
                output_tokens=50,
            )
        ],
    )
    qwen_flash = QwenFlashWriterAdapter(
        model_id="qwen-flash-exact-v1",
        cost_rates=rates,
        responses=[
            RecordedWriterResponse(
                payload=_valid_writer_payload(scope, WriterTask.EXTRACTION, value="Lives in Salem"),
                input_tokens=1000,
                output_tokens=500,
                embedding_tokens=100,
            )
        ],
    )
    qwen_plus = QwenPlusWriterAdapter(
        model_id="qwen-plus-exact-v1",
        responses=[
            RecordedWriterResponse(
                payload=_valid_writer_payload(scope, WriterTask.CONSOLIDATION, value="Merged note"),
                input_tokens=200,
                output_tokens=100,
            )
        ],
    )
    deepseek = DeepSeekFlashWriterAdapter(
        model_id="deepseek-flash-exact-v1",
        responses=[
            RecordedWriterResponse(
                payload=_valid_writer_payload(
                    scope, WriterTask.CORRECTION, op="update", value="Moved to Erode"
                ),
                input_tokens=150,
                output_tokens=75,
            )
        ],
    )

    router = WriterRouter(
        {
            WriterTask.EXTRACTION: qwen_flash,
            WriterTask.CONSOLIDATION: qwen_plus,
            WriterTask.CORRECTION: deepseek,
            WriterTask.EVALUATION: gemini,
        },
        reply_provider_name="gemini",
        reply_provider_model_id="gemini-reply-prod-separate",
    )

    reply_info = router.reply_provider_info()
    assert reply_info["separate_from_writer_routes"] is True
    assert reply_info["model_id"] == "gemini-reply-prod-separate"

    msgs = [{"message_id": "m1", "role": "user", "content": "test"}]
    r_ext = await router.run(scope, WriterTask.EXTRACTION, msgs)
    r_con = await router.run(scope, WriterTask.CONSOLIDATION, msgs)
    r_cor = await router.run(scope, WriterTask.CORRECTION, msgs)
    r_eva = await router.run(scope, WriterTask.EVALUATION, msgs)

    assert (r_ext.writer_name, r_ext.model_id) == ("qwen_flash", "qwen-flash-exact-v1")
    assert r_ext.cost_source == CostSource.SIMULATED_ESTIMATE
    assert r_ext.estimated_inr > 0.0
    assert (r_con.writer_name, r_con.model_id) == ("qwen_plus", "qwen-plus-exact-v1")
    assert r_con.cost_source == CostSource.ZERO_LOCAL
    assert (r_cor.writer_name, r_cor.model_id) == ("deepseek_flash", "deepseek-flash-exact-v1")
    assert (r_eva.writer_name, r_eva.model_id) == ("gemini", "gemini-writer-exact-v1")

    totals = router.total_usage()
    assert totals["model_calls"] == 4
    assert totals["retries"] == 0
    assert totals["input_tokens"] == 1450
    assert totals["output_tokens"] == 725
    assert totals["embedding_tokens"] == 100
    assert totals["cost_source"] == CostSource.SIMULATED_ESTIMATE.value

    # Live calls are strictly blocked for all 4 writers
    for cls in (GeminiWriterAdapter, QwenFlashWriterAdapter, QwenPlusWriterAdapter, DeepSeekFlashWriterAdapter):
        with pytest.raises(ProviderUnavailableError):
            cls(live_mode=True)


@pytest.mark.asyncio
async def test_writer_router_retries_without_substitution_or_data_drop() -> None:
    scope = _scope()
    qwen_flash = QwenFlashWriterAdapter(
        model_id="qwen-flash-retry",
        responses=[
            "{malformed json",
            WriterTimeoutError("simulated timeout"),
            RecordedWriterResponse(
                payload=_valid_writer_payload(scope, WriterTask.EXTRACTION, value="Recovered fact"),
                input_tokens=50,
                output_tokens=20,
            ),
        ],
    )
    fallback_canary = QwenPlusWriterAdapter(model_id="must-never-be-called")
    router = WriterRouter(
        {
            WriterTask.EXTRACTION: qwen_flash,
            WriterTask.CONSOLIDATION: fallback_canary,
        },
        max_retries=2,
    )
    msgs = [{"message_id": "m1", "role": "user", "content": "private user text"}]
    res = await router.run(scope, WriterTask.EXTRACTION, msgs)

    assert res.raw_error is None
    assert res.retries == 2
    assert res.writer_name == "qwen_flash"
    assert fallback_canary.usage.model_calls == 0
    assert router.usage_by_writer["qwen_flash"].retries == 2
    assert router.usage_by_writer["qwen_flash"].model_calls == 3

    # Simulated 429 retry exhaustion: never substitutes, never drops caller messages, no raw text logged
    deepseek = DeepSeekFlashWriterAdapter(
        model_id="deepseek-429",
        responses=[
            WriterRateLimitError("429 too many requests"),
            WriterRateLimitError("429 still limited"),
            WriterRateLimitError("429 exhausted"),
        ],
    )
    router.set_route(WriterTask.CORRECTION, deepseek)
    original_msgs = [{"message_id": "m_keep", "role": "user", "content": "do_not_drop_secret"}]
    failed = await router.run(scope, WriterTask.CORRECTION, original_msgs)

    assert failed.raw_error is not None
    assert "WriterRateLimitError" in failed.raw_error
    assert failed.retries == 2
    attempts_for_corr = [a for a in router.attempt_log if a["task"] == "correction"]
    assert len(attempts_for_corr) == 3
    assert all(a["writer_name"] == "deepseek_flash" for a in attempts_for_corr)
    assert fallback_canary.usage.model_calls == 0
    assert original_msgs == [{"message_id": "m_keep", "role": "user", "content": "do_not_drop_secret"}]
    assert "do_not_drop_secret" not in json.dumps(router.failed_batches)


@pytest.mark.asyncio
async def test_writer_router_exhausted_429_records_failed_batch() -> None:
    scope = _scope()
    deepseek = DeepSeekFlashWriterAdapter(
        model_id="deepseek-429-all",
        responses=[
            WriterRateLimitError("429 #1"),
            WriterRateLimitError("429 #2"),
            WriterRateLimitError("429 #3"),
        ],
    )
    canary = QwenPlusWriterAdapter(model_id="never-used")
    router = WriterRouter(
        {
            WriterTask.CORRECTION: deepseek,
            WriterTask.CONSOLIDATION: canary,
        },
        max_retries=2,
    )
    msgs = [{"message_id": "m429", "role": "user", "content": "sensitive_msg_text"}]
    res = await router.run(scope, WriterTask.CORRECTION, msgs)

    assert res.raw_error is not None
    assert res.ops == ()
    assert res.retries == 2
    assert canary.usage.model_calls == 0
    assert len(router.failed_batches) == 1
    assert router.failed_batches[0]["message_ids"] == ["m429"]
    assert "sensitive_msg_text" not in json.dumps(router.failed_batches)


@pytest.mark.asyncio
async def test_writer_router_non_retryable_unsupported_task_fails_without_substitution() -> None:
    scope = _scope()
    restricted = QwenFlashWriterAdapter(allowed_tasks={WriterTask.EXTRACTION})
    canary = GeminiWriterAdapter(model_id="never-substitute")
    router = WriterRouter(
        {
            WriterTask.CORRECTION: restricted,
            WriterTask.EVALUATION: canary,
        },
        max_retries=3,
    )
    msgs = [{"message_id": "m1", "role": "user", "content": "hi"}]
    res = await router.run(scope, WriterTask.CORRECTION, msgs)

    assert res.raw_error is not None
    assert "UnsupportedFeatureError" in res.raw_error
    assert res.retries == 0
    assert restricted.usage.model_calls == 0
    assert canary.usage.model_calls == 0


# ---------------------------------------------------------------------------
# 6. Compatibility Matrices Honesty Verification
# ---------------------------------------------------------------------------


def test_compatibility_matrices_are_honest_about_unverified_live_items() -> None:
    assert set(ENGINE_COMPATIBILITY_MATRIX.keys()) == set(ENGINE_NAMES)
    assert ENGINE_COMPATIBILITY_MATRIX["mem0"]["implementation_status"] == "stub"
    assert ENGINE_COMPATIBILITY_MATRIX["mem0"]["verification_status"] == "unverified_live"
    assert ENGINE_COMPATIBILITY_MATRIX["card"]["verification_status"] == "mocked_contract"
    assert ENGINE_COMPATIBILITY_MATRIX["improved_anril"]["verification_status"] == "local_integration"
    for info in ENGINE_COMPATIBILITY_MATRIX.values():
        assert info["quality_benchmark_status"] == "not_evaluated_offline_mock_only"
        assert info["live_unverified_items"]

    assert set(WRITER_COMPATIBILITY_MATRIX.keys()) == {
        "gemini",
        "qwen_flash",
        "qwen_plus",
        "deepseek_flash",
    }
    for info in WRITER_COMPATIBILITY_MATRIX.values():
        assert info["live_api_verification"] == "unverified_live"
        assert info["pricing_status"] == "unverified_live"
        assert info["quality_benchmark_status"] == "not_evaluated_offline_mock_only"
        assert info["live_unverified_items"]
