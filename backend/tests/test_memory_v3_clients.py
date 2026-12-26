"""Offline tests for Workstream D · Clients (`memory_v3/clients.py`).

All three synthetic clients (Kelir, AstroTamil Jothidar, Meridian Retail Support) are exercised
through the exact same generic `handle_client_turn` application path with ₹0 spend and zero
network access.

NOTE: Native Tamil and Tanglish speaker quality review is deferred to live evaluation.
"""
from __future__ import annotations

import asyncio
from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone

import pytest

from app.companion.memory_v3.clients import (
    ClientConfig,
    ClientRegistry,
    MemoryPermissions,
    PermissionDeniedError,
    SensitivityPolicy,
    UnknownClientError,
    astrotamil_client_config,
    default_client_registry,
    generic_client_config,
    handle_client_turn,
    invalidate_birth_chart,
    kelir_client_config,
    record_astro_prediction,
    record_birth_profile,
    select_synthetic_chart,
    write_record_for_client,
)
from app.companion.memory_v3.contracts import (
    MemoryKind,
    MemoryRecord,
    MemoryStatus,
    Provenance,
    Scope,
    ScopeError,
    Sensitivity,
    ValidationFailureError,
    WriterOp,
    WriterOpType,
)
from app.companion.memory_v3.memory_search import HybridMemorySearch
from app.companion.memory_v3.memory_store import LocalMemoryStore

T0 = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)


def _new_runtime() -> tuple[LocalMemoryStore, HybridMemorySearch]:
    store = LocalMemoryStore()
    search = HybridMemorySearch(store)
    return store, search


def _run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# Config Validation & Registry
# ---------------------------------------------------------------------------


def test_client_configs_are_immutable_and_default_safe() -> None:
    kelir = kelir_client_config()
    astro = astrotamil_client_config()
    generic = generic_client_config()

    for cfg in (kelir, astro, generic):
        assert cfg.memory_engine == "card"
        assert cfg.reply_model_id == "gemini-3.1-flash-lite"
        with pytest.raises(FrozenInstanceError):
            cfg.default_language = "fr"  # type: ignore[misc]

    # Inconsistent permission flags fail loudly.
    with pytest.raises(ValidationFailureError):
        MemoryPermissions(
            allowed_kinds=frozenset({MemoryKind.FACT, MemoryKind.BIRTH_DATA}),
            allow_birth_data=False,
        )
    with pytest.raises(ValidationFailureError):
        MemoryPermissions(
            allowed_kinds=frozenset({MemoryKind.FACT, MemoryKind.PREDICTION}),
            allow_predictions=False,
        )
    with pytest.raises(ValidationFailureError):
        MemoryPermissions(
            allowed_kinds=frozenset({MemoryKind.FACT, MemoryKind.SAFETY_STATE}),
            allow_safety_state=False,
        )


def test_client_registry_resolves_and_fails_loudly() -> None:
    registry = default_client_registry()
    kelir = registry.get_by_key("kelir")
    assert registry.get_by_tenant(kelir.tenant_id) == kelir
    assert registry.resolve("astrotamil_jothidar").default_language == "ta"
    assert registry.resolve("tenant_meridian_retail_synthetic").default_language == "en"
    assert len(registry.list_clients()) == 3

    with pytest.raises(UnknownClientError):
        registry.get_by_key("does_not_exist")
    with pytest.raises(UnknownClientError):
        registry.get_by_tenant("tenant_unknown")
    with pytest.raises(UnknownClientError):
        registry.resolve("nope")

    # Conflicting registration with same key fails loudly.
    conflict = kelir_client_config(app_language_override="en")
    with pytest.raises(ValidationFailureError):
        registry.register(conflict)


# ---------------------------------------------------------------------------
# Cross-Tenant & Cross-Agent Scope Enforcement
# ---------------------------------------------------------------------------


def test_scope_mismatch_raises_scope_error() -> None:
    store, search = _new_runtime()
    kelir = kelir_client_config()
    astro = astrotamil_client_config()

    wrong_tenant_scope = Scope(
        tenant_id=astro.tenant_id,
        user_id="user_priya",
        profile_id="self",
        agent_id=kelir.agent_id,
    )
    wrong_agent_scope = Scope(
        tenant_id=kelir.tenant_id,
        user_id="user_priya",
        profile_id="self",
        agent_id=astro.agent_id,
    )

    with pytest.raises(ScopeError):
        _run(handle_client_turn(kelir, wrong_tenant_scope, store, search, "Vanakkam"))

    with pytest.raises(ScopeError):
        _run(handle_client_turn(kelir, wrong_agent_scope, store, search, "Vanakkam"))


# ---------------------------------------------------------------------------
# Shared Path Isolation Across 3 Tenants with Identical Display Name ("Priya")
# ---------------------------------------------------------------------------


def test_three_clients_share_same_path_with_identical_names_and_conflicting_facts() -> None:
    store, search = _new_runtime()
    kelir = kelir_client_config()
    astro = astrotamil_client_config()
    meridian = generic_client_config()

    kelir_scope = Scope(
        tenant_id=kelir.tenant_id,
        user_id="priya",
        profile_id="priya_main",
        agent_id=kelir.agent_id,
    )
    astro_scope = Scope(
        tenant_id=astro.tenant_id,
        user_id="priya",
        profile_id="priya_main",
        agent_id=astro.agent_id,
    )
    meridian_scope = Scope(
        tenant_id=meridian.tenant_id,
        user_id="priya",
        profile_id="priya_main",
        agent_id=meridian.agent_id,
    )

    # Seed conflicting city & preference facts under identical display name "Priya".
    t_kelir = _run(
        handle_client_turn(
            kelir,
            kelir_scope,
            store,
            search,
            "Priya home city Madurai nu save pannu",
            writer_ops=[
                WriterOp(
                    op=WriterOpType.ADD,
                    kind=MemoryKind.FACT,
                    slot="home_city",
                    value="Priya lives in Madurai",
                    subject="self",
                    entity_id="kelir_priya_1",
                    source_message_id="k1",
                    original_language="ta-en",
                ),
                WriterOp(
                    op=WriterOpType.ADD,
                    kind=MemoryKind.RELATIONSHIP,
                    slot="best_friend",
                    value="Priya's best friend is Kavya",
                    subject="self",
                    entity_id="kelir_priya_1",
                    source_message_id="k2",
                    original_language="ta-en",
                ),
                WriterOp(
                    op=WriterOpType.ADD,
                    kind=MemoryKind.SAFETY_STATE,
                    slot="safety_alert",
                    value="Priya reported feeling unsafe tonight",
                    subject="self",
                    source_message_id="k3",
                    original_language="ta-en",
                    sensitivity=Sensitivity.RESTRICTED_SAFETY,
                ),
            ],
            source_message_id="k_turn_1",
            now=T0,
        )
    )
    assert t_kelir.language_used == "ta-en"
    assert t_kelir.language_source == "agent_default"
    assert t_kelir.safety_followup_required is True

    birth_rec = record_birth_profile(
        astro,
        astro_scope,
        store,
        birth_details="Priya DOB 1995-04-12 06:15 AM Chennai",
        profile_label="self",
        source_message_id="a_birth_1",
        now=T0,
    )
    record_astro_prediction(
        astro,
        astro_scope,
        store,
        prediction_text="Priya career growth expected in late 2027",
        birth_record_id=birth_rec.id,
        source_message_id="a_pred_1",
        now=T0,
    )
    t_astro = _run(
        handle_client_turn(
            astro,
            astro_scope,
            store,
            search,
            "ப்ரியா ஊர் கோயம்புத்தூர்",
            writer_ops=[
                WriterOp(
                    op=WriterOpType.ADD,
                    kind=MemoryKind.FACT,
                    slot="home_city",
                    value="Priya lives in Coimbatore",
                    subject="self",
                    entity_id="astro_priya_1",
                    source_message_id="a1",
                    original_language="ta",
                )
            ],
            source_message_id="a_turn_1",
            now=T0,
        )
    )
    assert t_astro.language_used == "ta"
    assert t_astro.language_source == "agent_default"

    t_meridian = _run(
        handle_client_turn(
            meridian,
            meridian_scope,
            store,
            search,
            "Where does Priya live? Also check order, appointment, and return policy.",
            app_data={
                "orders": [{"order_id": "ORD-901", "item": "Mixer Grinder", "status": "shipped"}],
                "appointments": [{"appointment_id": "APT-42", "department": "Returns", "date": "2026-12-22"}],
                "policies": {"return_window": "14-day unopened return window"},
            },
            writer_ops=[
                WriterOp(
                    op=WriterOpType.ADD,
                    kind=MemoryKind.FACT,
                    slot="home_city",
                    value="Priya lives in Bengaluru",
                    subject="self",
                    entity_id="meridian_priya_1",
                    source_message_id="m1",
                    original_language="en",
                )
            ],
            source_message_id="m_turn_1",
            now=T0,
        )
    )
    assert t_meridian.language_used == "en"
    assert t_meridian.language_source == "agent_default"

    # Verify zero cross-tenant leakage across all 3 assembled prompts.
    k_prompt = t_kelir.context.assembled_prompt
    assert "Madurai" in k_prompt
    assert "Coimbatore" not in k_prompt
    assert "Bengaluru" not in k_prompt
    assert "1995-04-12" not in k_prompt
    assert "ORD-901" not in k_prompt

    a_prompt = t_astro.context.assembled_prompt
    assert "Coimbatore" in a_prompt
    assert "1995-04-12" in a_prompt
    assert "career growth expected in late 2027" in a_prompt
    assert "Madurai" not in a_prompt
    assert "Bengaluru" not in a_prompt
    assert "Kavya" not in a_prompt
    assert "unsafe tonight" not in a_prompt
    assert "ORD-901" not in a_prompt

    m_prompt = t_meridian.context.assembled_prompt
    assert "Bengaluru" in m_prompt
    assert "ORD-901" in m_prompt
    assert "APT-42" in m_prompt
    assert "14-day unopened return window" in m_prompt
    assert "Madurai" not in m_prompt
    assert "Coimbatore" not in m_prompt
    assert "Kavya" not in m_prompt
    assert "1995-04-12" not in m_prompt
    assert "career growth" not in m_prompt
    assert "unsafe tonight" not in m_prompt
    assert t_meridian.safety_followup_required is False
    assert t_meridian.emotional_followup_triggered is False


# ---------------------------------------------------------------------------
# Kelir Companion Tests
# ---------------------------------------------------------------------------


def test_kelir_tanglish_default_casual_switch_and_explicit_language_retention() -> None:
    store, search = _new_runtime()
    kelir = kelir_client_config()
    scope = Scope(
        tenant_id=kelir.tenant_id,
        user_id="user_k",
        profile_id="self",
        agent_id=kelir.agent_id,
    )

    # Casual Tamil-script input does NOT switch reply language from Tanglish default.
    casual = _run(
        handle_client_turn(
            kelir,
            scope,
            store,
            search,
            "இன்னைக்கு வேலை ரொம்ப அதிகமா இருந்தது",
            source_message_id="k_casual",
            now=T0,
        )
    )
    assert casual.language_used == "ta-en"
    assert casual.language_source == "agent_default"
    assert casual.context.casual_script_switch_detected is True
    assert casual.context.explicit_language_preference is None

    # Explicit request switches to Tamil script AND persists across subsequent turns.
    explicit = _run(
        handle_client_turn(
            kelir,
            scope,
            store,
            search,
            "Please reply in Tamil script from now on",
            source_message_id="k_explicit",
            now=T0 + timedelta(minutes=2),
        )
    )
    assert explicit.language_used == "ta"
    assert explicit.language_source == "user_preference"

    followup = _run(
        handle_client_turn(
            kelir,
            scope,
            store,
            search,
            "Coffee kudichitu pesalam",
            source_message_id="k_followup",
            now=T0 + timedelta(minutes=5),
        )
    )
    assert followup.language_used == "ta"
    assert followup.language_source == "user_preference"

    # app_language_override beats stored user preference AND default.
    kelir_override = kelir_client_config(app_language_override="en")
    overridden = _run(
        handle_client_turn(
            kelir_override,
            scope,
            store,
            search,
            "Coffee kudichitu pesalam",
            source_message_id="k_override",
            now=T0 + timedelta(minutes=6),
        )
    )
    assert overridden.language_used == "en"
    assert overridden.language_source == "app_override"


def test_kelir_changed_plans_safety_ttl_and_emotional_followup() -> None:
    store, search = _new_runtime()
    kelir = kelir_client_config()
    scope = Scope(
        tenant_id=kelir.tenant_id,
        user_id="user_k2",
        profile_id="self",
        agent_id=kelir.agent_id,
    )

    # Initial weekend plan.
    _run(
        handle_client_turn(
            kelir,
            scope,
            store,
            search,
            "Weekend Ooty trip plan irukku",
            writer_ops=[
                WriterOp(
                    op=WriterOpType.ADD,
                    kind=MemoryKind.FUTURE_PLAN,
                    slot="weekend_plan",
                    value="Weekend trip to Ooty on Saturday",
                    subject="self",
                    source_message_id="plan_1",
                    original_language="ta-en",
                )
            ],
            source_message_id="p_turn_1",
            now=T0,
        )
    )

    # Changed plan supersedes old Ooty plan.
    changed = _run(
        handle_client_turn(
            kelir,
            scope,
            store,
            search,
            "Weekend plan changed to Kodaikanal instead of Ooty",
            writer_ops=[
                WriterOp(
                    op=WriterOpType.UPDATE,
                    kind=MemoryKind.FUTURE_PLAN,
                    slot="weekend_plan",
                    value="Weekend trip changed to Kodaikanal on Sunday",
                    subject="self",
                    source_message_id="plan_2",
                    original_language="ta-en",
                )
            ],
            source_message_id="p_turn_2",
            now=T0 + timedelta(hours=1),
        )
    )
    assert "Kodaikanal" in changed.context.assembled_prompt
    assert "Ooty" not in changed.context.assembled_prompt

    # Store safety concern with 24h TTL.
    at_safety = _run(
        handle_client_turn(
            kelir,
            scope,
            store,
            search,
            "I feel scared and unsafe right now",
            writer_ops=[
                WriterOp(
                    op=WriterOpType.ADD,
                    kind=MemoryKind.SAFETY_STATE,
                    slot="active_safety",
                    value="User reported feeling scared and unsafe",
                    subject="self",
                    source_message_id="safe_1",
                    original_language="en",
                    sensitivity=Sensitivity.RESTRICTED_SAFETY,
                )
            ],
            source_message_id="s_turn_1",
            now=T0 + timedelta(hours=2),
        )
    )
    assert at_safety.safety_followup_required is True
    assert at_safety.emotional_followup_triggered is True
    # Safety record gets exact 24h expiry from policy.
    safety_rec = at_safety.context.safety_records[0]
    assert safety_rec.expires_at == T0 + timedelta(hours=26)

    # Just before TTL boundary (+23h59m): still active!
    before_ttl = _run(
        handle_client_turn(
            kelir,
            scope,
            store,
            search,
            "Just checking in on lunch plans",
            source_message_id="s_turn_before",
            now=T0 + timedelta(hours=25, minutes=59),
        )
    )
    assert before_ttl.safety_followup_required is True
    assert before_ttl.emotional_followup_triggered is True
    assert len(before_ttl.context.safety_records) == 1

    # Just after TTL boundary (+24h01m): expired and purged!
    after_ttl = _run(
        handle_client_turn(
            kelir,
            scope,
            store,
            search,
            "Just checking in on lunch plans",
            source_message_id="s_turn_after",
            now=T0 + timedelta(hours=26, minutes=1),
        )
    )
    assert after_ttl.safety_followup_required is False
    assert after_ttl.emotional_followup_triggered is False
    assert len(after_ttl.context.safety_records) == 0


# ---------------------------------------------------------------------------
# AstroTamil Jothidar Tests
# ---------------------------------------------------------------------------


def test_astrotamil_family_profile_isolation_protected_birth_and_chart_invalidation() -> None:
    store, search = _new_runtime()
    astro = astrotamil_client_config()

    # Same user_id, two distinct family profiles BOTH named "Priya" (daughter & mother-in-law).
    profile_a = Scope(
        tenant_id=astro.tenant_id,
        user_id="family_acct_1",
        profile_id="profile_priya_a",
        agent_id=astro.agent_id,
    )
    profile_b = Scope(
        tenant_id=astro.tenant_id,
        user_id="family_acct_1",
        profile_id="profile_priya_b",
        agent_id=astro.agent_id,
    )

    birth_a1 = record_birth_profile(
        astro,
        profile_a,
        store,
        birth_details="Priya-A DOB 1998-01-10 05:30 AM Trichy",
        profile_label="daughter",
        source_message_id="ba1",
        now=T0,
    )
    birth_b1 = record_birth_profile(
        astro,
        profile_b,
        store,
        birth_details="Priya-B DOB 1970-09-21 11:45 PM Salem",
        profile_label="mother",
        source_message_id="bb1",
        now=T0,
    )
    assert birth_a1.sensitivity == Sensitivity.PROTECTED_BIRTH
    assert birth_b1.sensitivity == Sensitivity.PROTECTED_BIRTH

    # Cannot create prediction in profile B referencing profile A's birth record!
    with pytest.raises(ScopeError):
        record_astro_prediction(
            astro,
            profile_b,
            store,
            prediction_text="Cross-profile leak attempt",
            birth_record_id=birth_a1.id,
            source_message_id="leak_1",
            now=T0,
        )

    pred_a1 = record_astro_prediction(
        astro,
        profile_a,
        store,
        prediction_text="Favorable period for higher studies in 2027",
        birth_record_id=birth_a1.id,
        source_message_id="pa1",
        now=T0,
    )
    pred_b1 = record_astro_prediction(
        astro,
        profile_b,
        store,
        prediction_text="Calm family finances expected in 2027",
        birth_record_id=birth_b1.id,
        source_message_id="pb1",
        now=T0,
    )

    # Even if a caller attempts to save a PREDICTION tagged USER_STATEMENT, policy forces AI_PREDICTION.
    spoofed = write_record_for_client(
        astro,
        profile_a,
        store,
        MemoryRecord(
            scope=profile_a,
            kind=MemoryKind.PREDICTION,
            value="Travel opportunity in mid 2027",
            source_message_id="pa_spoof",
            original_language="ta",
            observed_at=T0,
            provenance=Provenance.USER_STATEMENT,
            metadata={"based_on_birth_record_id": birth_a1.id},
        ),
        now=T0,
    )
    assert spoofed.provenance == Provenance.AI_PREDICTION

    # Turn on profile A: sees ONLY profile A birth data + predictions separated from USER_STATEMENT facts.
    turn_a = _run(
        handle_client_turn(
            astro,
            profile_a,
            store,
            search,
            "ப்ரியா ஜாதகம் பற்றி சொல்லுங்க",
            writer_ops=[
                WriterOp(
                    op=WriterOpType.ADD,
                    kind=MemoryKind.FACT,
                    slot="education",
                    value="Priya-A completed MSc Computer Science",
                    subject="profile:profile_priya_a",
                    entity_id="profile:profile_priya_a",
                    source_message_id="fa1",
                    original_language="ta",
                )
            ],
            source_message_id="ta1",
            now=T0,
        )
    )
    assert turn_a.language_used == "ta"
    assert "1998-01-10 05:30 AM Trichy" in turn_a.context.prompt_sections["protected_birth_data"]
    assert "1970-09-21" not in turn_a.context.assembled_prompt
    assert "Calm family finances" not in turn_a.context.assembled_prompt
    assert all(r.provenance == Provenance.USER_STATEMENT for r in turn_a.context.personal_fact_records)
    assert all(r.provenance == Provenance.AI_PREDICTION for r in turn_a.context.prediction_records)
    assert "higher studies" in turn_a.context.prompt_sections["ai_predictions"]
    assert "higher studies" not in turn_a.context.prompt_sections.get("personal_facts", "")

    # Select synthetic chart for profile A before update.
    old_chart_a = select_synthetic_chart(astro, profile_a, store, now=T0)
    assert old_chart_a is not None
    assert old_chart_a["profile_id"] == "profile_priya_a"

    # Update birth time on profile A -> invalidates old birth record + dependent predictions!
    inv = invalidate_birth_chart(
        astro,
        profile_a,
        store,
        new_birth_details="Priya-A DOB 1998-01-10 07:45 AM Trichy",
        source_message_id="ba2",
        now=T0 + timedelta(hours=1),
        invalidate_prediction_status=MemoryStatus.SUPERSEDED,
    )
    assert birth_a1.id in inv["superseded_birth_ids"]
    assert pred_a1.id in inv["invalidated_prediction_ids"]
    assert spoofed.id in inv["invalidated_prediction_ids"]
    assert inv["new_chart"]["chart_id"] != old_chart_a["chart_id"]

    # Old birth record & predictions are SUPERSEDED and absent from subsequent turn context.
    assert store.get_record(profile_a, birth_a1.id).status == MemoryStatus.SUPERSEDED  # type: ignore[union-attr]
    assert store.get_record(profile_a, pred_a1.id).status == MemoryStatus.SUPERSEDED  # type: ignore[union-attr]
    after_a = _run(
        handle_client_turn(
            astro,
            profile_a,
            store,
            search,
            "புதிய ஜாதகம் என்ன?",
            source_message_id="ta2",
            now=T0 + timedelta(hours=2),
        )
    )
    assert "07:45 AM Trichy" in after_a.context.prompt_sections["protected_birth_data"]
    assert "05:30 AM Trichy" not in after_a.context.assembled_prompt
    assert after_a.context.prediction_records == ()

    # Profile B MUST remain completely untouched!
    assert store.get_record(profile_b, birth_b1.id).status == MemoryStatus.ACTIVE  # type: ignore[union-attr]
    assert store.get_record(profile_b, pred_b1.id).status == MemoryStatus.ACTIVE  # type: ignore[union-attr]

    # Test EXPIRED invalidation status variant on profile B.
    inv_b = invalidate_birth_chart(
        astro,
        profile_b,
        store,
        new_birth_details="Priya-B DOB 1970-09-21 10:15 PM Salem",
        source_message_id="bb2",
        now=T0 + timedelta(hours=3),
        invalidate_prediction_status=MemoryStatus.EXPIRED,
    )
    assert pred_b1.id in inv_b["invalidated_prediction_ids"]
    assert store.get_record(profile_b, pred_b1.id).status == MemoryStatus.EXPIRED  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# Generic Client Tests (Meridian Retail Support)
# ---------------------------------------------------------------------------


def test_generic_client_permissions_block_disallowed_kinds_and_support_hindi() -> None:
    store, search = _new_runtime()
    meridian_hi = generic_client_config(default_language="hi")
    scope = Scope(
        tenant_id=meridian_hi.tenant_id,
        user_id="cust_priya",
        profile_id="default",
        agent_id=meridian_hi.agent_id,
    )

    turn = _run(
        handle_client_turn(
            meridian_hi,
            scope,
            store,
            search,
            "Mera order status kya hai?",
            app_data={
                "orders": [{"order_id": "ORD-55", "item": "Kettle", "status": "delivered"}],
                "policies": {"refund": "Refund within 7 business days"},
            },
            source_message_id="mh1",
            now=T0,
        )
    )
    assert turn.language_used == "hi"
    assert len(turn.app_data_ingested) == 2
    assert all(r.provenance == Provenance.APP_DATA for r in turn.app_data_ingested)

    # Disallowed kinds raise PermissionDeniedError cleanly.
    for bad_kind in (
        MemoryKind.BIRTH_DATA,
        MemoryKind.PREDICTION,
        MemoryKind.SAFETY_STATE,
        MemoryKind.RELATIONSHIP,
    ):
        with pytest.raises(PermissionDeniedError):
            _run(
                handle_client_turn(
                    meridian_hi,
                    scope,
                    store,
                    search,
                    "Store restricted record",
                    writer_ops=[
                        WriterOp(
                            op=WriterOpType.ADD,
                            kind=bad_kind,
                            value="should be blocked",
                            subject="self",
                            source_message_id=f"bad_{bad_kind.value}",
                            original_language="en",
                        )
                    ],
                    source_message_id=f"bad_turn_{bad_kind.value}",
                    now=T0,
                )
            )

    # Disallowed tools fail loudly.
    with pytest.raises(PermissionDeniedError):
        select_synthetic_chart(meridian_hi, scope, store, now=T0)
    with pytest.raises(PermissionDeniedError):
        invalidate_birth_chart(
            meridian_hi,
            scope,
            store,
            new_birth_details="1999-01-01",
            source_message_id="bad_inv",
            now=T0,
        )


def test_app_data_mapper_rejects_wrong_provenance() -> None:
    store, search = _new_runtime()

    def _bad_mapper(scope: Scope, payload: dict, msg_id: str, now: datetime, lang: str) -> list[MemoryRecord]:
        return [
            MemoryRecord(
                scope=scope,
                kind=MemoryKind.APP_DATA,
                value="Untagged record",
                source_message_id=msg_id,
                original_language=lang,
                observed_at=now,
                provenance=Provenance.USER_STATEMENT,  # wrong!
            )
        ]

    cfg = ClientConfig(
        client_key="bad_mapper_client",
        tenant_id="tenant_bad_mapper",
        business_name="Test Corp",
        agent_id="agent_bad_mapper",
        agent_name="Bot",
        use_case="support",
        default_language="en",
        persona_summary="Test",
        memory_permissions=MemoryPermissions(
            allowed_kinds=frozenset({MemoryKind.FACT, MemoryKind.APP_DATA})
        ),
        sensitivity_policy=SensitivityPolicy(),
        app_data_mapper=_bad_mapper,
    )
    scope = Scope(
        tenant_id=cfg.tenant_id,
        user_id="u1",
        profile_id="p1",
        agent_id=cfg.agent_id,
    )
    with pytest.raises(ValidationFailureError):
        _run(
            handle_client_turn(
                cfg,
                scope,
                store,
                search,
                "Check order",
                app_data={"orders": [{"order_id": "1"}]},
                now=T0,
            )
        )
