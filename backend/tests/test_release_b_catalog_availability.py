"""Tests for customer catalog role allowlists, credential availability, and tenant isolation."""

from __future__ import annotations

import dataclasses
import json
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.companion import config_catalog as catalog
from app.companion.agent_config import (
    Actor,
    AgentConfigStore,
    ClientPolicy,
    CredentialRef,
    UNITS_PER_USD,
)
from app.routes import release_b_config

ADMIN = Actor(user_id="sys-admin", role="system_admin")


def _make_catalog_client(
    store: AgentConfigStore,
    *,
    tenant_id: str = "tenant-a",
    role: str = "tenant_owner",
    user_id: str = "user-a",
) -> TestClient:
    release_b_config.set_config_store_for_tests(store)
    app = FastAPI()

    async def _fake_tenant():
        return {"tenant_id": tenant_id, "role": role, "user_id": user_id}

    app.dependency_overrides[release_b_config.require_companions_manage] = _fake_tenant
    app.include_router(release_b_config.companion_config_router, prefix="/api/v1/companions")
    return TestClient(app)


def _policy(tenant_id: str = "tenant-a", **overrides) -> ClientPolicy:
    base = dict(
        tenant_id=tenant_id,
        allowed_reply_models=("deepseek/deepseek-v4.1-flash-1214",),
        allowed_writer_models=("openai/gpt-6-luna",),
        allowed_engines=("mem0_oss",),
        allowed_presets=("balanced",),
        daily_limit_usd_pico=5 * UNITS_PER_USD,
    )
    base.update(overrides)
    return ClientPolicy(**base)


def _add_cred(
    store: AgentConfigStore,
    *,
    tenant_id: str = "tenant-a",
    cred_id: str,
    owner_type: str = "anril_managed",
    provider: str,
    route_id: str,
    isolation_verified: bool = True,
    workspace_tag: str | None = None,
) -> CredentialRef:
    return store.register_credential_ref(
        CredentialRef(
            id=cred_id,
            tenant_id=tenant_id,
            owner_type=owner_type,
            provider=provider,
            route_id=route_id,
            secret_ref=f"vault://{tenant_id}/{cred_id}-secret-path",
            masked_tail="9876",
            workspace_tag=workspace_tag,
            isolation_verified=isolation_verified,
        ),
        ADMIN,
    )


def test_dual_capable_writer_only_model_is_excluded_from_allowed_reply_models():
    store = AgentConfigStore()
    store.put_policy(
        _policy(
            allowed_reply_models=("google/gemini-3.8-flash",),
            allowed_writer_models=("openai/gpt-6-luna",),
        ),
        ADMIN,
    )
    res = _make_catalog_client(store).get("/api/v1/companions/config/catalog")
    assert res.status_code == 200
    body = res.json()
    assert body["policy_configured"] is True
    assert body["allowed_reply_models"] == ["google/gemini-3.8-flash"]
    assert body["allowed_writer_models"] == ["openai/gpt-6-luna"]
    assert "openai/gpt-6-luna" not in body["allowed_reply_models"]
    assert {m["model_id"] for m in body["models"]} == {
        "google/gemini-3.8-flash",
        "openai/gpt-6-luna",
    }


def test_dual_capable_reply_only_model_is_excluded_from_allowed_writer_models():
    store = AgentConfigStore()
    store.put_policy(
        _policy(
            allowed_reply_models=("deepseek/deepseek-v4.1-flash-1214",),
            allowed_writer_models=("openai/gpt-6-luna",),
        ),
        ADMIN,
    )
    res = _make_catalog_client(store).get("/api/v1/companions/config/catalog")
    assert res.status_code == 200
    body = res.json()
    assert body["allowed_reply_models"] == ["deepseek/deepseek-v4.1-flash-1214"]
    assert body["allowed_writer_models"] == ["openai/gpt-6-luna"]
    assert "deepseek/deepseek-v4.1-flash-1214" not in body["allowed_writer_models"]


def test_blocked_models_are_excluded_from_models_and_role_allowlists():
    store = AgentConfigStore()
    store.put_policy(
        _policy(
            allowed_reply_models=("deepseek/deepseek-v4.1-flash-1214", "google/gemini-3.8-flash"),
            allowed_writer_models=("openai/gpt-6-luna",),
        ),
        ADMIN,
    )
    full = catalog.export_catalog()
    full["models"] = [
        {**m, "verification_status": "blocked"} if m["model_id"] == "google/gemini-3.8-flash" else m
        for m in full["models"]
    ]
    with patch.object(catalog, "export_catalog", return_value=full):
        body = _make_catalog_client(store).get("/api/v1/companions/config/catalog").json()
    assert body["allowed_reply_models"] == ["deepseek/deepseek-v4.1-flash-1214"]
    assert body["allowed_writer_models"] == ["openai/gpt-6-luna"]
    assert [m["model_id"] for m in body["models"]] == [
        "deepseek/deepseek-v4.1-flash-1214",
        "openai/gpt-6-luna",
    ]


def test_credential_availability_tracks_provider_and_configured_route():
    store = AgentConfigStore()
    store.put_policy(
        _policy(
            allowed_reply_models=("deepseek/deepseek-v4.1-flash-1214", "google/gemini-3.8-flash"),
            allowed_writer_models=("openai/gpt-6-luna",),
            provider_routes={
                "google": "direct_google",
                "anthropic": "anthropic_byok",
                "embedding": "direct_google",
            },
        ),
        ADMIN,
    )
    client = _make_catalog_client(store)

    # Initially no credentials configured -> all False
    body_empty = client.get("/api/v1/companions/config/catalog").json()
    assert body_empty["provider_credentials"] == {
        "deepseek": False,
        "openai": False,
        "google": False,
    }
    assert body_empty["route_credentials"] == {
        "openrouter": False,
        "openrouter_standard": False,
        "direct_google": False,
    }
    assert body_empty["provider_routes"] == {"google": "direct_google"}
    assert all(m["credential_available"] is False for m in body_empty["models"])

    # Configure openrouter (satisfies deepseek ONLY, NOT openai's openrouter_standard or direct_google)
    _add_cred(store, cred_id="cred-or", provider="openrouter", route_id="openrouter")
    body_or = client.get("/api/v1/companions/config/catalog").json()
    assert body_or["provider_credentials"] == {
        "deepseek": True,
        "openai": False,
        "google": False,
    }
    by_id = {m["model_id"]: m for m in body_or["models"]}
    assert by_id["deepseek/deepseek-v4.1-flash-1214"]["credential_available"] is True
    assert by_id["openai/gpt-6-luna"]["credential_available"] is False
    assert by_id["google/gemini-3.8-flash"]["credential_available"] is False

    # Configure direct_google -> google becomes True (even though google_byok is absent)
    _add_cred(store, cred_id="cred-dg", provider="google", route_id="direct_google")
    body_dg = client.get("/api/v1/companions/config/catalog").json()
    assert body_dg["provider_credentials"]["google"] is True
    assert body_dg["route_credentials"]["direct_google"] is True
    by_id_dg = {m["model_id"]: m for m in body_dg["models"]}
    assert by_id_dg["google/gemini-3.8-flash"]["credential_available"] is True

    # If policy switches google route back to google_byok, direct_google no longer satisfies it
    store.put_policy(
        _policy(
            allowed_reply_models=("deepseek/deepseek-v4.1-flash-1214", "google/gemini-3.8-flash"),
            allowed_writer_models=("openai/gpt-6-luna",),
            provider_routes={
                "google": "google_byok",
                "anthropic": "anthropic_byok",
                "embedding": "direct_google",
            },
        ),
        ADMIN,
        expected_version=1,
    )
    body_byok_route = client.get("/api/v1/companions/config/catalog").json()
    assert body_byok_route["provider_credentials"]["google"] is False
    assert body_byok_route["route_credentials"]["google_byok"] is False
    assert body_byok_route["provider_routes"] == {"google": "google_byok"}
    by_id_byok = {m["model_id"]: m for m in body_byok_route["models"]}
    assert by_id_byok["google/gemini-3.8-flash"]["credential_available"] is False


def test_platform_byok_and_fallback_credentials_match_resolve_effective():
    store = AgentConfigStore()
    # 1. Platform-funded (anril_managed) satisfies resolve_effective even without isolation_verified
    store.put_policy(
        _policy(
            default_funding_source="anril_managed",
            allowed_reply_models=("deepseek/deepseek-v4.1-flash-1214",),
            allowed_writer_models=("openai/gpt-6-luna",),
        ),
        ADMIN,
    )
    _add_cred(
        store,
        cred_id="cred-plat-or",
        owner_type="anril_managed",
        provider="openrouter",
        route_id="openrouter",
        isolation_verified=False,
    )
    _add_cred(
        store,
        cred_id="cred-plat-ors",
        owner_type="anril_managed",
        provider="openrouter",
        route_id="openrouter_standard",
        isolation_verified=True,
    )
    _add_cred(
        store,
        cred_id="cred-plat-emb",
        owner_type="anril_managed",
        provider="google",
        route_id="direct_google",
        isolation_verified=True,
    )
    actor = Actor(user_id="user-a", role="tenant_owner", tenant_id="tenant-a")
    store.create_agent_config(
        "tenant-a",
        "agent-1",
        actor,
        overrides={
            "engine": "mem0_oss",
            "reply_model_id": "deepseek/deepseek-v4.1-flash-1214",
            "writer_model_id": "openai/gpt-6-luna",
        },
    )
    client = _make_catalog_client(store)

    eff_plat = store.resolve_effective("tenant-a", "agent-1", actor=actor)
    body_plat = client.get("/api/v1/companions/config/catalog").json()
    assert not any(r.startswith("reply:") for r in eff_plat.unavailable_reasons)
    assert body_plat["provider_credentials"]["deepseek"] is True
    assert body_plat["provider_credentials"]["openai"] is True
    assert all(m["credential_available"] is True for m in body_plat["models"])

    # 2. Switch to customer_byok without fallback -> anril_managed no longer satisfies it
    store.put_policy(
        _policy(
            default_funding_source="customer_byok",
            credit_fallback_enabled=False,
            allowed_reply_models=("deepseek/deepseek-v4.1-flash-1214",),
            allowed_writer_models=("openai/gpt-6-luna",),
        ),
        ADMIN,
        expected_version=1,
    )
    eff_byok_missing = store.resolve_effective("tenant-a", "agent-1", actor=actor)
    body_byok_missing = client.get("/api/v1/companions/config/catalog").json()
    assert any(r.startswith("reply:missing_credential:") for r in eff_byok_missing.unavailable_reasons)
    assert body_byok_missing["provider_credentials"] == {"deepseek": False, "openai": False}
    assert all(m["credential_available"] is False for m in body_byok_missing["models"])

    # 3. Enable fallback to anril_managed -> resolves True again to match resolve_effective
    store.put_policy(
        _policy(
            default_funding_source="customer_byok",
            credit_fallback_enabled=True,
            credit_fallback_sources=("anril_managed",),
            allowed_reply_models=("deepseek/deepseek-v4.1-flash-1214",),
            allowed_writer_models=("openai/gpt-6-luna",),
        ),
        ADMIN,
        expected_version=2,
    )
    eff_fb = store.resolve_effective("tenant-a", "agent-1", actor=actor)
    body_fb = client.get("/api/v1/companions/config/catalog").json()
    assert not any(r.startswith("reply:") for r in eff_fb.unavailable_reasons)
    assert body_fb["provider_credentials"] == {"deepseek": True, "openai": True}

    # 4. Unverified isolation on customer_byok (no fallback) -> False matching resolve_effective
    store.put_policy(
        _policy(
            default_funding_source="customer_byok",
            credit_fallback_enabled=False,
            allowed_reply_models=("deepseek/deepseek-v4.1-flash-1214",),
            allowed_writer_models=("openai/gpt-6-luna",),
        ),
        ADMIN,
        expected_version=3,
    )
    _add_cred(
        store,
        cred_id="cred-byok-unverified",
        owner_type="customer_byok",
        provider="openrouter",
        route_id="openrouter",
        isolation_verified=False,
        workspace_tag="ws-unverified",
    )
    eff_unver = store.resolve_effective("tenant-a", "agent-1", actor=actor)
    body_unver = client.get("/api/v1/companions/config/catalog").json()
    assert any(r.startswith("reply:credential_isolation_unverified:") for r in eff_unver.unavailable_reasons)
    assert body_unver["provider_credentials"]["deepseek"] is False

    # 5. Revoking an active credential flips availability back to False
    verified_cred = _add_cred(
        store,
        cred_id="cred-byok-verified",
        owner_type="customer_byok",
        provider="openrouter",
        route_id="openrouter",
        isolation_verified=True,
        workspace_tag="ws-verified",
    )
    assert client.get("/api/v1/companions/config/catalog").json()["provider_credentials"]["deepseek"] is True
    store.revoke_credential_ref("tenant-a", verified_cred.id, ADMIN)
    assert client.get("/api/v1/companions/config/catalog").json()["provider_credentials"]["deepseek"] is False


def test_tenant_isolation_and_no_secret_leakage():
    store = AgentConfigStore()
    store.put_policy(
        _policy(
            tenant_id="tenant-a",
            allowed_reply_models=("google/gemini-3.8-flash", "deepseek/deepseek-v4.1-flash-1214"),
            allowed_writer_models=("openai/gpt-6-luna",),
            provider_routes={"google": "direct_google", "anthropic": "anthropic_byok", "embedding": "direct_google"},
        ),
        ADMIN,
    )
    store.put_policy(
        _policy(
            tenant_id="tenant-b",
            allowed_reply_models=("google/gemini-3.8-flash", "deepseek/deepseek-v4.1-flash-1214"),
            allowed_writer_models=("openai/gpt-6-luna",),
            provider_routes={"google": "direct_google", "anthropic": "anthropic_byok", "embedding": "direct_google"},
        ),
        ADMIN,
    )
    _add_cred(
        store,
        tenant_id="tenant-a",
        cred_id="cred-a-google-unique",
        provider="google",
        route_id="direct_google",
        workspace_tag="ws-secret-tenant-a",
    )
    _add_cred(
        store,
        tenant_id="tenant-a",
        cred_id="cred-a-or-unique",
        provider="openrouter",
        route_id="openrouter",
        workspace_tag="ws-secret-or-a",
    )

    client_a = _make_catalog_client(store, tenant_id="tenant-a", user_id="user-a")
    body_a = client_a.get("/api/v1/companions/config/catalog").json()
    assert body_a["provider_credentials"]["google"] is True
    assert body_a["provider_credentials"]["deepseek"] is True

    # Tenant B must see False even if passing ?tenant_id=tenant-a
    client_b = _make_catalog_client(store, tenant_id="tenant-b", user_id="user-b")
    res_b = client_b.get("/api/v1/companions/config/catalog?tenant_id=tenant-a")
    assert res_b.status_code == 200
    body_b = res_b.json()
    assert body_b["provider_credentials"] == {"deepseek": False, "openai": False, "google": False}
    assert all(m["credential_available"] is False for m in body_b["models"])

    # Neither response may leak secret refs, tails, workspace tags, cred IDs, or foreign tenant IDs
    for serialized in (json.dumps(body_a), json.dumps(body_b)):
        assert "vault://" not in serialized
        assert "secret_ref" not in serialized
        assert "masked_tail" not in serialized
        assert "9876" not in serialized
        assert "ws-secret" not in serialized
        assert "cred-a-" not in serialized
        assert "sk-" not in serialized
    assert "tenant-a" not in json.dumps(body_b)


def test_unconfigured_policy_returns_safe_empty_defaults():
    store = AgentConfigStore()
    # Even if tenant-a has policy and creds, tenant-b with no policy gets policy_configured=False
    store.put_policy(_policy(tenant_id="tenant-a"), ADMIN)
    _add_cred(store, tenant_id="tenant-a", cred_id="cred-a-or", provider="openrouter", route_id="openrouter")

    res = _make_catalog_client(store, tenant_id="tenant-b", user_id="user-b").get(
        "/api/v1/companions/config/catalog"
    )
    assert res.status_code == 200
    body = res.json()
    assert body["policy_configured"] is False
    assert body["models"] == []
    assert body["allowed_reply_models"] == []
    assert body["allowed_writer_models"] == []
    assert body["provider_credentials"] == {}
    assert body["route_credentials"] == {}
    assert body["provider_routes"] == {}
    assert "permissions" not in body
    assert [p["id"] for p in body["presets"]] == ["balanced"]
    assert all(not e["new_agent_allowed"] for e in body["engines"])
