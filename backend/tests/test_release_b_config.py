"""Phase 1 tests: shared config catalogue, presets, policies, per-agent config, concurrency, audit."""

from __future__ import annotations

import os
import pytest

from app.companion import config_catalog as cat
from app.companion import agent_config as ac
from app.companion.agent_config import (
    Actor,
    AgentConfigStore,
    ClientPolicy,
    ConfigError,
    ConflictError,
    CredentialRef,
    ExtractionTiming,
    MigrationRequiredError,
    PermissionDeniedError,
    UNITS_PER_USD,
    default_new_agent_config,
    release_b_defaults_enabled,
)

ADMIN = Actor(user_id="admin-1", role="system_admin")
OWNER_A = Actor(user_id="owner-a", role="tenant_owner", tenant_id="tenant-a")
OWNER_B = Actor(user_id="owner-b", role="tenant_owner", tenant_id="tenant-b")
MEMBER_A = Actor(user_id="member-a", role="tenant_member", tenant_id="tenant-a")


# The three things somebody must pick for an agent (no default fills them).
PICKS = {"engine": "mem0_oss", "writer_model_id": "openai/gpt-6-luna",
         "reply_model_id": "deepseek/deepseek-v4.1-flash-1214"}


def _base_policy(tenant_id: str = "tenant-a", **overrides) -> ClientPolicy:
    data = dict(
        tenant_id=tenant_id,
        allowed_reply_models=(
            "deepseek/deepseek-v4.1-flash-1214",
            "google/gemini-3.8-flash",
            "anthropic/claude-sonnet-5.5",
            "anthropic/claude-sonnet-5.6",
        ),
        allowed_writer_models=(
            "openai/gpt-6-luna",
            "deepseek/deepseek-v4.1-flash-1214",
            "anthropic/claude-haiku-5.5",
        ),
        allowed_engines=("mem0_oss",),
        allowed_presets=("balanced", "economy", "companion", "tamil_specialist", "claude", "premium", "custom"),
        allow_advanced_timing=True,
        allow_specialised_writers=True,
        allow_small_talk=True,
        allow_fallbacks=True,
        allow_sharing=True,
        allow_retention_edit=True,
        daily_limit_usd_pico=10 * UNITS_PER_USD,
        monthly_limit_usd_pico=100 * UNITS_PER_USD,
        max_retention_memory_days=365,
        max_retention_chat_days=90,
    )
    data.update(overrides)
    return ClientPolicy(**data)


def _register_anril_creds(store: AgentConfigStore, tenant_id: str = "tenant-a") -> None:
    store.register_credential_ref(
        CredentialRef(
            id=f"or-{tenant_id}",
            tenant_id=tenant_id,
            owner_type="anril_managed",
            provider="openrouter",
            route_id="openrouter",
            secret_ref=f"vault://{tenant_id}/or",
            masked_tail="1234",
            isolation_verified=True,
        ),
        ADMIN,
    )
    store.register_credential_ref(
        CredentialRef(
            id=f"ors-{tenant_id}",
            tenant_id=tenant_id,
            owner_type="anril_managed",
            provider="openrouter",
            route_id="openrouter_standard",
            secret_ref=f"vault://{tenant_id}/ors",
            masked_tail="1234",
            isolation_verified=True,
        ),
        ADMIN,
    )
    store.register_credential_ref(
        CredentialRef(
            id=f"gbyok-{tenant_id}",
            tenant_id=tenant_id,
            owner_type="anril_managed",
            provider="openrouter",
            route_id="google_byok",
            secret_ref=f"vault://{tenant_id}/gbyok",
            masked_tail="5678",
            isolation_verified=True,
        ),
        ADMIN,
    )


    store.register_credential_ref(
        CredentialRef(id=f"gdirect-{tenant_id}", tenant_id=tenant_id, owner_type="anril_managed",
                      provider="google", route_id="direct_google", secret_ref=f"vault://{tenant_id}/gdirect",
                      masked_tail="8765", isolation_verified=True), ADMIN)


def test_embeddings_default_direct_without_changing_chat_or_explicit_embedding_routes():
    policy = _base_policy()
    assert cat.FIXED_EMBEDDING_DEFAULT_ROUTE == "direct_google"
    assert policy.provider_routes["embedding"] == "direct_google"
    assert policy.provider_routes["google"] == "google_byok"
    assert _base_policy(provider_routes={"embedding": "google_byok"}).provider_routes["embedding"] == "google_byok"


def test_catalog_inventory_matches_18_decisions():
    assert len(cat.reply_models()) == 14
    assert len(cat.writer_models()) == 9
    gemini_lite = cat.get_model("google/gemini-3.1-flash-lite")
    assert gemini_lite.can_reply and not gemini_lite.can_write
    luna = cat.get_model("openai/gpt-6-luna")
    assert luna.service_tier == "default"  # Never flex
    assert cat.FIXED_EMBEDDING_MODEL == "gemini-embedding-2"
    assert cat.FIXED_EMBEDDING_DIMS == 768
    with pytest.raises(ValueError, match="mem0"):
        cat.validate_engine_token("mem0")
    assert cat.validate_engine_token("card", allow_legacy=True) == "card"
    for retired in ("card_v2", "ninai"):
        with pytest.raises(ValueError, match="removed"):
            cat.validate_engine_token(retired, allow_legacy=True)
    with pytest.raises(ValueError):
        cat.validate_engine_token("card", allow_legacy=False)


def test_preset_switch_to_custom_on_model_change():
    assert cat.classify_preset(
        preset_id="balanced",
        engine="mem0_oss",
        writer_model_id="openai/gpt-6-luna",
        reply_model_id="deepseek/deepseek-v4.1-flash-1214",
    ) == "balanced"
    assert cat.classify_preset(
        preset_id="balanced",
        engine="mem0_oss",
        writer_model_id="openai/gpt-6-luna",
        reply_model_id="google/gemini-3.8-flash",
    ) == "custom"
    assert cat.classify_preset(
        preset_id="experimental",
        engine="mem0_oss",
        writer_model_id="anthropic/claude-haiku-5.5",
        reply_model_id="deepseek/deepseek-v4.1-flash-1214",
    ) == "custom"


def test_legacy_agent_stays_pinned_and_untouched():
    store = AgentConfigStore()
    store.put_policy(_base_policy(), ADMIN)
    legacy_row = {"id": "legacy-1", "memory_level": 1, "memory_engine": "card", "model": "google/gemini-3.1-flash-lite", "language": "ta"}
    eff = store.resolve_effective("tenant-a", "legacy-1", actor=OWNER_A, legacy_companion=legacy_row)
    assert eff.mode == "legacy_pinned"
    assert eff.engine == "card"
    assert eff.memory_enabled is False
    assert eff.reply_model_id == "google/gemini-3.1-flash-lite"
    assert eff.config_version == 0
    assert store.get_agent_config_internal("tenant-a", "legacy-1") is None


def test_new_agent_defaults_and_sibling_isolation():
    store = AgentConfigStore()
    store.put_policy(_base_policy(), ADMIN)
    _register_anril_creds(store)

    a1 = store.create_agent_config("tenant-a", "agent-1", OWNER_A, overrides=PICKS)
    a2 = store.create_agent_config("tenant-a", "agent-2", OWNER_A, overrides=PICKS)
    assert a1.preset_id == "custom"   # no preset was named, so none is claimed
    assert a1.engine == "mem0_oss"
    assert a1.reply_model_id == "deepseek/deepseek-v4.1-flash-1214"
    assert a1.writer_model_id == "openai/gpt-6-luna"
    assert a1.memory_enabled is True
    assert a1.extraction_timing.mode == "per_exchange"
    assert a1.small_talk_enabled is False
    assert a1.sharing_enabled is False
    assert a1.reply_fallback_chain == ()
    assert a1.writer_fallback_chain == ()

    # Changing policy does NOT mutate saved sibling configs (no live inheritance).
    store.put_policy(
        _base_policy(allowed_reply_models=("google/gemini-3.8-flash",)),
        ADMIN,
        expected_version=1,
    )
    assert store.get_agent_config("tenant-a", "agent-1", OWNER_A).reply_model_id == "deepseek/deepseek-v4.1-flash-1214"
    assert store.get_agent_config("tenant-a", "agent-2", OWNER_A).reply_model_id == "deepseek/deepseek-v4.1-flash-1214"

    # Editing agent-1 leaves agent-2 untouched.
    updated = store.update_agent_config(
        "tenant-a", "agent-1", {"reply_model_id": "google/gemini-3.8-flash"}, OWNER_A, expected_version=1
    )
    assert updated.config_version == 2
    assert updated.preset_id == "custom"
    assert store.get_agent_config("tenant-a", "agent-2", OWNER_A).config_version == 1
    assert store.get_agent_config("tenant-a", "agent-2", OWNER_A).reply_model_id == "deepseek/deepseek-v4.1-flash-1214"


def test_optimistic_concurrency_and_engine_switch_guard():
    store = AgentConfigStore()
    store.put_policy(_base_policy(), ADMIN)
    store.create_agent_config("tenant-a", "agent-1", OWNER_A, overrides=PICKS)
    store.update_agent_config("tenant-a", "agent-1", {"memory_enabled": False}, OWNER_A, expected_version=1)

    with pytest.raises(ConflictError):
        store.update_agent_config("tenant-a", "agent-1", {"memory_enabled": True}, OWNER_A, expected_version=1)

    with pytest.raises(MigrationRequiredError):
        store.update_agent_config("tenant-a", "agent-1", {"engine": "ninai"}, OWNER_A, expected_version=2)


def test_permissions_tenant_isolation_and_secret_rejection():
    store = AgentConfigStore()
    with pytest.raises(PermissionDeniedError):
        store.put_policy(_base_policy(), OWNER_A)
    store.put_policy(_base_policy(allowed_presets=("balanced",), allow_small_talk=False), ADMIN)
    store.create_agent_config("tenant-a", "agent-1", OWNER_A, overrides=PICKS)

    # Cross-tenant reads & writes denied
    with pytest.raises(PermissionDeniedError):
        store.get_agent_config("tenant-a", "agent-1", OWNER_B)
    with pytest.raises(PermissionDeniedError):
        store.get_policy("tenant-a", OWNER_B)
    with pytest.raises(PermissionDeniedError):
        store.resolve_effective("tenant-a", "agent-1", actor=OWNER_B)
    with pytest.raises(PermissionDeniedError):
        store.create_agent_config("tenant-a", "agent-x", MEMBER_A, overrides=PICKS)

    # Disallowed preset & feature denied
    with pytest.raises(PermissionDeniedError):
        store.create_agent_config("tenant-a", "agent-2", OWNER_A, overrides={**PICKS, "preset_id": "premium"})
    with pytest.raises(PermissionDeniedError):
        store.update_agent_config(
            "tenant-a", "agent-1",
            {"small_talk_enabled": True, "small_talk_model_id": "deepseek/deepseek-v4.1-flash-1214"},
            OWNER_A, expected_version=1,
        )

    # Plaintext secrets rejected
    with pytest.raises(ConfigError):
        store.update_agent_config(
            "tenant-a", "agent-1", {"language": "sk-1234567890abcdef"}, OWNER_A, expected_version=1
        )
    with pytest.raises(ConfigError):
        store.register_credential_ref(
            CredentialRef(
                id="bad", tenant_id="tenant-a", owner_type="customer_byok",
                provider="openrouter", route_id="openrouter",
                secret_ref="sk-secretplaintextkey123456", masked_tail="3456",
            ),
            ADMIN,
        )


def test_missing_embedding_byok_blocks_activation_without_silent_fallback():
    store = AgentConfigStore()
    store.put_policy(_base_policy(default_funding_source="customer_byok", credit_fallback_enabled=False,
                                 provider_routes={"embedding": "google_byok"}), ADMIN)
    store.register_credential_ref(
        CredentialRef(
            id="byok-or", tenant_id="tenant-a", owner_type="customer_byok",
            provider="openrouter", route_id="openrouter",
            secret_ref="vault://tenant-a/byok-or", masked_tail="9999", isolation_verified=True,
        ),
        ADMIN,
    )
    store.register_credential_ref(
        CredentialRef(
            id="byok-ors", tenant_id="tenant-a", owner_type="customer_byok",
            provider="openrouter", route_id="openrouter_standard",
            secret_ref="vault://tenant-a/byok-ors", masked_tail="9999", isolation_verified=True,
        ),
        ADMIN,
    )
    # Also register anril_managed google_byok — must NOT be silently picked!
    store.register_credential_ref(
        CredentialRef(
            id="anril-g", tenant_id="tenant-a", owner_type="anril_managed",
            provider="openrouter", route_id="google_byok",
            secret_ref="vault://anril/g", masked_tail="1111", isolation_verified=True,
        ),
        ADMIN,
    )
    store.create_agent_config("tenant-a", "agent-1", OWNER_A, overrides=PICKS)
    eff = store.resolve_effective("tenant-a", "agent-1", actor=OWNER_A)
    assert eff.mode == "configuration_required"
    assert any(r.startswith("embedding:missing_credential:google_byok:customer_byok") for r in eff.unavailable_reasons)
    assert eff.embedding_funding_source is None
    assert eff.memory_enabled is True  # Never silently turns memory off


def test_rollout_flag_defaults_off(monkeypatch):
    monkeypatch.delenv("ANRIL_RELEASE_B_DEFAULTS_ENABLED", raising=False)
    assert release_b_defaults_enabled() is False
    monkeypatch.setenv("ANRIL_RELEASE_B_DEFAULTS_ENABLED", "1")
    assert release_b_defaults_enabled() is True


def test_no_preset_claims_to_be_the_default_and_the_screen_is_told_which_to_suggest():
    payload = cat.export_catalog()
    assert "defaults" not in payload
    texts = [p["description"] for p in payload["presets"]] + [m["notes"] for m in payload["models"]]
    assert not any("Default for new agents" in t for t in texts)
    assert payload["suggested_presets"] == {"ta-en": "companion", "ta": "tamil_specialist", "en": "balanced"}
    assert "custom" in {p["id"] for p in payload["presets"]}


def test_a_preset_fills_no_language_either():
    store = AgentConfigStore()
    store.put_policy(_base_policy(allowed_presets=("balanced", "tamil_specialist")), ADMIN)
    saved = store.create_agent_config("tenant-a", "a1", OWNER_A, overrides={**PICKS, "preset_id": "tamil_specialist"},
)
    assert saved.language == ac.AgentConfig.__dataclass_fields__["language"].default
    assert saved.language != cat.get_preset("tamil_specialist").target_language


def test_a_stored_policy_may_still_name_a_retired_writer_but_not_a_reply_only_model():
    _base_policy(allowed_writer_models=("google/gemini-3.8-flash", "anthropic/claude-sonnet-5.5")).validate()
    with pytest.raises(ConfigError, match="writer"):
        _base_policy(allowed_writer_models=("google/gemini-3.1-flash-lite",)).validate()


def test_the_newly_priced_models_are_not_marked_confirmed():
    for model_id in ("anthropic/claude-haiku-5.5", "anthropic/claude-sonnet-5.5", "anthropic/claude-sonnet-5.6",
                     "qwen/qwen3.8-27b"):
        entry = cat.get_model(model_id)
        assert entry.ref_input_usd_per_1m and entry.ref_output_usd_per_1m and not entry.ref_price_verified
