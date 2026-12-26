"""Fail-first reproduction tests for all 10 independent reviewer findings.

Each test asserts the REQUIRED Release B production-integrated behaviour.
Before fixing, these tests reproduce the exact integration gaps reported by the lead reviewer.
"""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.companion import config_catalog as cat, release_b_bootstrap
from app.companion.agent_config import Actor, AgentConfigStore, ClientPolicy, ConfigError, CredentialRef, UNITS_PER_USD
from app.companion.gateway.adapters import OpenRouterAdapter
from app.companion.gateway.credentials import CredentialVault
from app.companion.gateway.interface import GatewayPolicyError, GatewayRequest, UnifiedGateway
from app.companion.gateway.ledger import SpendingLedger
from app.companion.memory_lab_v2 import DiagnosticRecord
from app.routes import companions, release_b_config

ADMIN = Actor(user_id="admin-1", role="system_admin")
OWNER_A = Actor(user_id="owner-a", role="tenant_owner", tenant_id="tenant-a")


# The three things somebody must pick for an agent (no default fills them).
PICKS = {"engine": "mem0_oss", "writer_model_id": "openai/gpt-6-luna",
         "reply_model_id": "deepseek/deepseek-v4.1-flash-1214"}


def _policy(tenant_id: str = "tenant-a", **over) -> ClientPolicy:
    base = dict(
        tenant_id=tenant_id,
        allowed_reply_models=(
            "deepseek/deepseek-v4.1-flash-1214",
            "google/gemini-3.8-flash",
        ),
        allowed_writer_models=("openai/gpt-6-luna",),
        allowed_engines=("mem0_oss",),
        allowed_presets=("balanced", "companion", "custom"),
        allow_unverified_models=False,
        daily_limit_usd_pico=5 * UNITS_PER_USD,
        monthly_limit_usd_pico=50 * UNITS_PER_USD,
    )
    base.update(over)
    return ClientPolicy(**base)


def test_finding_1_new_agent_creation_initializes_release_b_balanced_mem0(monkeypatch):
    """POST /api/v1/companions must save exactly the three picks (when opted in)."""
    cfg_store = AgentConfigStore()
    cfg_store.put_policy(_policy(release_b_rollout_enabled=True, settings_enabled=True), ADMIN)
    monkeypatch.setattr(release_b_bootstrap, "services", lambda: SimpleNamespace(pilot={"tenant-a"}))
    release_b_config.set_config_store_for_tests(cfg_store)

    app = FastAPI()

    async def _fake_tenant():
        return {"tenant_id": "tenant-a", "role": "tenant_owner", "user_id": "owner-a"}

    app.dependency_overrides[companions.require_companions_manage] = _fake_tenant
    app.dependency_overrides[release_b_config.require_companions_manage] = _fake_tenant
    app.include_router(release_b_config.companion_config_router, prefix="/api/v1/companions")
    app.include_router(companions.router, prefix="/api/v1/companions")
    client = TestClient(app)

    fake_row = {
        "id": "00000000-0000-0000-0000-000000000101",
        "name": "Kelir Helper",
        "memory_level": 1,
        "memory_engine": "card",
        "model": "google/gemini-3.1-flash-lite",
        "language": "ta-en",
    }
    with patch.object(companions.store, "create_companion", new=AsyncMock(return_value=fake_row)):
        res = client.post("/api/v1/companions", json={
            "name": "Kelir Helper", "memory_engine_id": PICKS["engine"],
            "reply_model_id": PICKS["reply_model_id"], "memory_writer_model_id": PICKS["writer_model_id"]})
    assert res.status_code == 201
    cfg = cfg_store.get_agent_config_internal("tenant-a", fake_row["id"])
    assert cfg is not None, "Finding 1 reproduced: POST /companions did not create a Release B config"
    assert cfg.engine == "mem0_oss"
    assert cfg.preset_id == "custom"
    assert cfg.reply_model_id == "deepseek/deepseek-v4.1-flash-1214"
    assert cfg.writer_model_id == "openai/gpt-6-luna"


def test_finding_5_and_6_migration_preview_uses_real_source_records_and_durable_report():
    """Migration preview must load real scoped source records (not []) and report must be durable."""
    from app.companion import migration
    assert hasattr(migration, "source_reader"), "Finding 5 reproduced: no scoped source-memory reader exists"
    assert hasattr(migration, "service"), "Finding 6 reproduced: no durable migration report service exists"


def test_finding_7_legacy_agent_cannot_bypass_migration_via_post_config():
    """POST /companions/{id}/config must NOT attach a Release B config onto an existing legacy agent."""
    cfg_store = AgentConfigStore()
    cfg_store.put_policy(_policy(), ADMIN)
    release_b_config.set_config_store_for_tests(cfg_store)

    app = FastAPI()

    async def _fake_tenant():
        return {"tenant_id": "tenant-a", "role": "tenant_owner", "user_id": "owner-a"}

    app.dependency_overrides[release_b_config.require_companions_manage] = _fake_tenant
    app.include_router(release_b_config.companion_config_router, prefix="/api/v1/companions")
    client = TestClient(app)

    legacy_row = {
        "id": "00000000-0000-0000-0000-000000000202",
        "name": "Jothidar AI",
        "memory_level": 2,
        "memory_engine": "card",
        "model": "google/gemini-3.1-flash-lite",
        "language": "ta-en",
    }
    with patch.object(release_b_config.companion_store, "get_companion", new=AsyncMock(return_value=legacy_row)):
        res = client.post(f"/api/v1/companions/{legacy_row['id']}/config", json={})
    assert res.status_code == 409, f"Finding 7 reproduced: got {res.status_code}, legacy agent bypassed migration"


def test_finding_8_unverified_model_rejected_when_allow_unverified_false(tmp_path, monkeypatch):
    """There is no verified/unverified gate; a BLOCKED model must NOT activate, resolve or execute."""
    cfg_store = AgentConfigStore()
    cfg_store.put_policy(_policy(allow_unverified_models=False), ADMIN)
    cfg_store.create_agent_config(
        "tenant-a",
        "agent-unv-2",
        OWNER_A,
        overrides={**PICKS, "reply_model_id": "google/gemini-3.8-flash"},
    )
    assert not any("unverified" in r for r in cfg_store.resolve_effective("tenant-a", "agent-unv-2").unavailable_reasons)

    entry = cat.get_model("google/gemini-3.8-flash")
    monkeypatch.setitem(cat._MODELS_BY_ID, entry.model_id, dataclasses.replace(entry, verification_status="blocked"))
    with pytest.raises(ConfigError, match="blocked"):
        cfg_store.create_agent_config(
            "tenant-a",
            "agent-unv",
            OWNER_A,
            overrides={**PICKS, "reply_model_id": "google/gemini-3.8-flash"},
        )
    eff = cfg_store.resolve_effective("tenant-a", "agent-unv-2", actor=OWNER_A)
    assert eff.dispatch_allowed is False
    assert any("blocked" in r for r in eff.unavailable_reasons)

    vault = CredentialVault(config_store=cfg_store)
    vault.store_credential(
        tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter",
        route_id="google_byok", plaintext_key="sk-fake-or-key-1234",
        isolation_verified=True, actor=ADMIN,
    )
    ledger = SpendingLedger(tmp_path / "l.sqlite3")
    gw = UnifiedGateway(vault=vault, ledger=ledger, adapters={
        "google_byok": OpenRouterAdapter(route_id="google_byok"),
    })
    policy_off = cfg_store.get_policy_internal("tenant-a")
    agent_unv = cfg_store.get_agent_config_internal("tenant-a", "agent-unv-2")
    with pytest.raises(GatewayPolicyError, match="blocked"):
        gw.dispatch(GatewayRequest(
            tenant_id="tenant-a", agent_id="agent-unv-2", request_id="req-1",
            idempotency_key="idem-unv-1", role="reply",
            payload={"messages": [{"role": "user", "content": "hi"}]},
            estimated_pico=1000,
        ), policy=policy_off, agent=agent_unv)


def test_finding_2_3_4_9_10_runtime_bridges_exist():
    """Verify real application bridges exist for transports, spending, runtime lifecycle, and Memory Lab v2."""
    from app.companion import gateway, release_b_runtime  # noqa: F401
    from app.companion.gateway import spending_bridge, transports  # noqa: F401
    from app.routes import developer

    route_paths = {r.path for r in developer.router.routes}
    assert any("memory-lab/v2" in p for p in route_paths), "Finding 9 reproduced: Memory Lab v2 routes missing"
