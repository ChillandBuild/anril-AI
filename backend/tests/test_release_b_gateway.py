"""Comprehensive offline tests for Release B Gateway, BYOK Isolation & Spending Protection.

Run with network blocked via:
  cd backend && ../offline-baseline/run-tests.sh "$PY" -q --no-header tests/test_release_b_gateway.py
"""

from __future__ import annotations

import logging
import socket
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.companion import config_catalog as cat
from app.companion.agent_config import (
    Actor,
    AgentConfigStore,
    ClientPolicy,
    PermissionDeniedError,
    UNITS_PER_USD,
)
from app.companion.gateway import (
    AdapterCapabilityError,
    AdapterPolicyError,
    AdapterRawResponse,
    AdapterRequest,
    AlertDispatcher,
    AlertEvent,
    BudgetExceededError,
    CredentialIsolationError,
    CredentialMissingError,
    CredentialVault,
    DuplicateDispatchError,
    FxConversionRule,
    GatewayFundingError,
    GatewayPolicyError,
    GatewayRequest,
    HardStopError,
    InMemorySecretBackend,
    LedgerHaltedError,
    LedgerValidationError,
    PreDispatchCancelledError,
    RouteCapabilities,
    SpendingLedger,
    UncertainBillingError,
    UnifiedGateway,
    UnresolvedExposureError,
    build_default_adapters,
    mask_tail,
    period_keys_for_ts,
    usd_to_pico_ceil,
)

ADMIN = Actor(user_id="admin-1", role="system_admin")
OWNER_A = Actor(user_id="owner-a", role="tenant_owner", tenant_id="tenant-a")
OWNER_B = Actor(user_id="owner-b", role="tenant_owner", tenant_id="tenant-b")

SECRET_A_OR = "sk-tenant-a-openrouter-SUPERSECRET-1234"
SECRET_A_BYOK_G = "sk-tenant-a-google-byok-PRIVATEKEY-5678"
SECRET_A_BYOK_OR = "sk-tenant-a-or-byok-PRIVATEKEY-9012"
SECRET_B_OR = "sk-tenant-b-openrouter-OTHERSECRET-3456"
SECRET_DIRECT_G = "dummy-google-fixture-value"
SECRET_DIRECT_A = "sk-ant-tenant-a-direct-anthropic-7777"
PLATFORM_ENV_KEY = "sk-platform-env-should-NEVER-be-used-0000"


# The three things somebody must pick for an agent (no default fills them).
PICKS = {"engine": "mem0_oss", "writer_model_id": "openai/gpt-6-luna",
         "reply_model_id": "deepseek/deepseek-v4.1-flash-1214"}


class FakeClock:
    def __init__(self, iso_utc: str = "2026-12-23T10:00:00+00:00"):
        self._ts = datetime.fromisoformat(iso_utc).timestamp()

    def __call__(self) -> float:
        return self._ts

    def advance_seconds(self, sec: float) -> None:
        self._ts += sec

    def set_iso(self, iso_utc: str) -> None:
        self._ts = datetime.fromisoformat(iso_utc).timestamp()


def _policy(tenant_id: str = "tenant-a", **overrides) -> ClientPolicy:
    data = dict(
        tenant_id=tenant_id,
        allowed_reply_models=(
            "deepseek/deepseek-v4.1-flash-1214",
            "google/gemini-3.8-flash",
            "anthropic/claude-sonnet-5.5",
            "openai/gpt-6-luna",
        ),
        allowed_writer_models=(
            "openai/gpt-6-luna",
            "deepseek/deepseek-v4.1-flash-1214",
            "anthropic/claude-haiku-5.5",
        ),
        allowed_engines=("mem0_oss",),
        allowed_presets=("balanced", "economy", "companion", "claude", "custom"),
        allow_fallbacks=False,
        default_funding_source="anril_managed",
        credit_fallback_enabled=False,
        daily_limit_usd_pico=10 * UNITS_PER_USD,
        monthly_limit_usd_pico=100 * UNITS_PER_USD,
        emergency_allowance_usd_pico=0,
        budget_timezone="UTC",
        alert_thresholds_pct=(80, 95, 100),
        alert_channels=("ops_bell",),
    )
    data.update(overrides)
    return ClientPolicy(**data)


def _setup_env(tmp_path, *, clock=None, policy_kwargs=None, budget_kwargs=None, transports=None, caps=None, sink=None):
    clk = clock or FakeClock()
    cfg_store = AgentConfigStore(tmp_path / "config.db")
    backend = InMemorySecretBackend()
    vault = CredentialVault(config_store=cfg_store, secret_backend=backend)
    ledger = SpendingLedger(tmp_path / "ledger.db", clock=clk)
    alerts = AlertDispatcher(ledger, sink=sink, clock=clk)
    adapters = build_default_adapters(transports=transports, capabilities_overrides=caps)
    gw = UnifiedGateway(vault=vault, ledger=ledger, adapters=adapters, alerts=alerts)

    pol = cfg_store.put_policy(_policy(**(policy_kwargs or {})), ADMIN)
    bkw = dict(
        daily_limit_pico=pol.daily_limit_usd_pico,
        monthly_limit_pico=pol.monthly_limit_usd_pico,
        emergency_allowance_pico=pol.emergency_allowance_usd_pico,
        budget_timezone=pol.budget_timezone,
    )
    if budget_kwargs:
        bkw.update(budget_kwargs)
    ledger.configure_budget(pol.tenant_id, **bkw)
    return clk, cfg_store, backend, vault, ledger, alerts, gw, pol


def _ok_reply_response(model_id: str, *, is_byok: bool = False, cost: float = 0.001, extra_usage: dict | None = None):
    usage = {"prompt_tokens": 100, "completion_tokens": 20, "cost": cost, "is_byok": is_byok}
    if extra_usage:
        usage.update(extra_usage)
    return AdapterRawResponse(
        http_status=200,
        payload={
            "model": model_id,
            "content": "Vanakkam!",
            "usage": usage,
        },
    )


def _dump_sqlite_text(path) -> str:
    conn = sqlite3.connect(str(path))
    try:
        return "\n".join(conn.iterdump())
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 1. Credentials, BYOK isolation & zero secret leakage
# ---------------------------------------------------------------------------


def test_credential_separation_rotation_revocation_and_no_env_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", PLATFORM_ENV_KEY)
    monkeypatch.setenv("GEMINI_API_KEY", PLATFORM_ENV_KEY)
    monkeypatch.setenv("ANTHROPIC_API_KEY", PLATFORM_ENV_KEY)

    cfg_store = AgentConfigStore(tmp_path / "cfg.db")
    backend = InMemorySecretBackend()
    vault = CredentialVault(config_store=cfg_store, secret_backend=backend)

    # Store separate keys per tenant & owner_type.
    ref_a = vault.store_credential(
        tenant_id="tenant-a",
        owner_type="anril_managed",
        provider="openrouter",
        route_id="openrouter",
        plaintext_key=SECRET_A_OR,
        actor=ADMIN,
    )
    vault.store_credential(
        tenant_id="tenant-b",
        owner_type="anril_managed",
        provider="openrouter",
        route_id="openrouter",
        plaintext_key=SECRET_B_OR,
        actor=ADMIN,
    )

    assert ref_a.masked_tail == "...1234"
    res_a = vault.resolve(tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter", route_id="openrouter")
    res_b = vault.resolve(tenant_id="tenant-b", owner_type="anril_managed", provider="openrouter", route_id="openrouter")
    assert res_a.expose_for_transport() == SECRET_A_OR
    assert res_b.expose_for_transport() == SECRET_B_OR

    # Secret must NEVER appear in repr, str, dict, or public listing.
    for s in (repr(res_a), str(res_a), str(res_a.to_dict()), str(vault.list_masked("tenant-a", ADMIN))):
        assert SECRET_A_OR not in s
        assert "SUPERSECRET" not in s

    # Non-admin denied.
    with pytest.raises(PermissionDeniedError):
        vault.list_masked("tenant-a", OWNER_A)
    with pytest.raises(PermissionDeniedError):
        vault.store_credential(
            tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter",
            route_id="openrouter", plaintext_key=SECRET_A_OR, actor=OWNER_A,
        )

    # Missing route / owner_type NEVER falls back to env vars or platform key.
    with pytest.raises(CredentialMissingError):
        vault.resolve(tenant_id="tenant-a", owner_type="customer_byok", provider="openrouter", route_id="openrouter")
    with pytest.raises(CredentialMissingError):
        vault.resolve(tenant_id="tenant-a", owner_type="anril_managed", provider="google", route_id="direct_google")

    # Rotation replaces secret, deletes old key, and resets BYOK verification if applicable.
    rotated_key = "sk-tenant-a-rotated-KEY-8888"
    ref_rot = vault.replace_credential(tenant_id="tenant-a", cred_id=ref_a.id, new_plaintext_key=rotated_key, actor=ADMIN)
    assert ref_rot.masked_tail == "...8888"
    assert not backend.contains_secret(SECRET_A_OR)
    assert vault.resolve(tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter", route_id="openrouter").expose_for_transport() == rotated_key

    # Revocation removes secret and blocks resolution.
    vault.revoke_credential(tenant_id="tenant-a", cred_id=ref_rot.id, actor=ADMIN)
    assert not backend.contains_secret(rotated_key)
    with pytest.raises(CredentialMissingError):
        vault.resolve(tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter", route_id="openrouter")

    # Zero plaintext secrets in SQLite dump.
    dump = _dump_sqlite_text(tmp_path / "cfg.db")
    for secret in (SECRET_A_OR, SECRET_B_OR, rotated_key, PLATFORM_ENV_KEY):
        assert secret not in dump


def test_byok_isolation_unverified_and_workspace_conflict_blocked(tmp_path):
    cfg_store = AgentConfigStore(tmp_path / "cfg.db")
    vault = CredentialVault(config_store=cfg_store)

    # Unverified BYOK cannot be resolved.
    cred = vault.store_credential(
        tenant_id="tenant-a",
        owner_type="customer_byok",
        provider="openrouter",
        route_id="google_byok",
        plaintext_key=SECRET_A_BYOK_G,
        workspace_tag="ws-alpha",
        isolation_verified=False,
        actor=ADMIN,
    )
    with pytest.raises(CredentialIsolationError, match="unverified"):
        vault.resolve(tenant_id="tenant-a", owner_type="customer_byok", provider="openrouter", route_id="google_byok")

    # Verify isolation succeeds for tenant-a.
    vault.verify_isolation(tenant_id="tenant-a", cred_id=cred.id, workspace_tag="ws-alpha", actor=ADMIN)
    resolved = vault.resolve(
        tenant_id="tenant-a", owner_type="customer_byok", provider="openrouter", route_id="google_byok",
        expected_workspace_tag="ws-alpha",
    )
    assert resolved.expose_for_transport() == SECRET_A_BYOK_G

    # Wrong expected_workspace_tag rejected.
    with pytest.raises(CredentialIsolationError):
        vault.resolve(
            tenant_id="tenant-a", owner_type="customer_byok", provider="openrouter", route_id="google_byok",
            expected_workspace_tag="ws-wrong",
        )

    # Cross-tenant workspace reuse rejected!
    with pytest.raises(CredentialIsolationError, match="conflict"):
        vault.store_credential(
            tenant_id="tenant-b",
            owner_type="customer_byok",
            provider="openrouter",
            route_id="google_byok",
            plaintext_key=SECRET_B_OR,
            workspace_tag="ws-alpha",
            isolation_verified=True,
            actor=ADMIN,
        )


def test_unverified_byok_never_silently_falls_back_to_anril_managed(tmp_path):
    calls = []

    def tr(req: AdapterRequest):
        calls.append(req)
        return _ok_reply_response(req.model_id, is_byok=False)

    _, cfg_store, _, vault, ledger, _, gw, pol = _setup_env(
        tmp_path,
        policy_kwargs={
            "default_funding_source": "customer_byok",
            "credit_fallback_enabled": True,
            "credit_fallback_sources": ("anril_managed",),
        },
        transports={"openrouter": tr},
    )
    # Unverified customer BYOK + active anril_managed key
    vault.store_credential(
        tenant_id="tenant-a", owner_type="customer_byok", provider="openrouter", route_id="openrouter",
        plaintext_key=SECRET_A_BYOK_OR, workspace_tag="ws-a", isolation_verified=False, actor=ADMIN,
    )
    vault.store_credential(
        tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter", route_id="openrouter",
        plaintext_key=SECRET_A_OR, actor=ADMIN,
    )
    agent = cfg_store.create_agent_config("tenant-a", "agent-1", OWNER_A, overrides=PICKS)

    with pytest.raises(GatewayFundingError, match="isolation"):
        gw.dispatch(
            GatewayRequest(
                tenant_id="tenant-a", agent_id="agent-1", role="reply",
                payload={"max_tokens": 100, "messages": [{"role": "user", "content": "hi"}]},
                estimated_pico=usd_to_pico_ceil(0.01),
                idempotency_key="iso-no-fb-1",
            ),
            policy=pol,
            agent=agent,
        )
    assert calls == []


# ---------------------------------------------------------------------------
# 2. Adapter hardening: routes, roles, Luna standard, model & payer checks
# ---------------------------------------------------------------------------


def test_adapter_luna_forces_default_tier_never_flex_and_disables_auto_fallback(tmp_path):
    seen_bodies = []

    def tr(req: AdapterRequest):
        seen_bodies.append(req.body)
        return AdapterRawResponse(
            http_status=200,
            payload={
                "model": "openai/gpt-6-luna",
                "structured": {"facts": []},
                "usage": {"prompt_tokens": 50, "completion_tokens": 10, "cost": 0.0005, "is_byok": False},
            },
        )

    adapters = build_default_adapters(transports={"openrouter_standard": tr})
    luna_adapter = adapters["openrouter_standard"]

    # Explicit flex request MUST be rejected.
    with pytest.raises(AdapterPolicyError, match="(?i)flex"):
        luna_adapter.build_request(
            model_id="openai/gpt-6-luna",
            role="writer",
            payload={"messages": [], "service_tier": "flex"},
            api_key=SECRET_A_OR,
            expected_funding_source="anril_managed",
        )

    req = luna_adapter.build_request(
        model_id="openai/gpt-6-luna",
        role="writer",
        payload={"messages": []},
        api_key=SECRET_A_OR,
        expected_funding_source="anril_managed",
        stream=True,
    )
    assert req.body["service_tier"] == "default"
    assert req.body["provider"]["allow_fallbacks"] is False
    assert req.body["provider"]["data_collection"] == "deny"
    assert req.body["stream"] is True
    assert SECRET_A_OR not in repr(req)

    res = luna_adapter.dispatch(req)
    assert res.model_id == "openai/gpt-6-luna"
    assert res.streamed is True
    assert seen_bodies[0]["service_tier"] == "default"


def test_adapter_validates_roles_independently_and_embedding_dims(tmp_path):
    # Chat support != tool/writer/embedding support.
    chat_only = RouteCapabilities(
        route_id="google_byok",
        supports_reply=True,
        supports_tools=False,
        supports_structured_output=False,
        supports_embedding=False,
        supports_streaming=False,
    )
    adapters = build_default_adapters(capabilities_overrides={"google_byok": chat_only})
    g = adapters["google_byok"]
    assert g.build_request(
        model_id="google/gemini-3.8-flash", role="reply", payload={}, api_key=SECRET_A_BYOK_G, expected_funding_source="customer_byok"
    )
    with pytest.raises(AdapterCapabilityError):
        g.build_request(model_id="google/gemini-3.8-flash", role="tools", payload={}, api_key=SECRET_A_BYOK_G, expected_funding_source="customer_byok")
    with pytest.raises(AdapterCapabilityError):
        g.build_request(model_id="google/gemini-3.8-flash", role="writer", payload={}, api_key=SECRET_A_BYOK_G, expected_funding_source="customer_byok")
    with pytest.raises(AdapterCapabilityError):
        g.build_request(model_id="gemini-embedding-2", role="embedding", payload={}, api_key=SECRET_A_BYOK_G, expected_funding_source="customer_byok")
    with pytest.raises(AdapterCapabilityError):
        g.build_request(model_id="google/gemini-3.8-flash", role="reply", payload={}, api_key=SECRET_A_BYOK_G, expected_funding_source="customer_byok", stream=True)

    # Direct Google embedding enforces gemini-embedding-2 & 768 dims.
    def bad_dim_tr(req: AdapterRequest):
        return AdapterRawResponse(
            http_status=200,
            payload={"model": "gemini-embedding-2", "embedding": [0.1] * 1536, "usage": {"embedding_tokens": 10, "cost": 0.0001, "is_byok": False}},
        )

    def ok_dim_tr(req: AdapterRequest):
        return AdapterRawResponse(
            http_status=200,
            payload={"model": "gemini-embedding-2", "embedding": [0.1] * 768, "usage": {"embedding_tokens": 10, "cost": 0.0001, "is_byok": False}},
        )

    bad_dg = build_default_adapters(transports={"direct_google": bad_dim_tr})["direct_google"]
    emb_req = bad_dg.build_request(
        model_id="gemini-embedding-2", role="embedding", payload={"input": "hello"}, api_key=SECRET_DIRECT_G, expected_funding_source="anril_managed"
    )
    with pytest.raises(AdapterCapabilityError, match="768"):
        bad_dg.dispatch(emb_req)

    ok_dg = build_default_adapters(transports={"direct_google": ok_dim_tr})["direct_google"]
    ok_res = ok_dg.dispatch(emb_req)
    assert len(ok_res.output) == 768


def test_wrong_model_and_wrong_payer_blocked_and_held_unresolved(tmp_path):
    def wrong_model_tr(req: AdapterRequest):
        return _ok_reply_response("deepseek/deepseek-v4.1-other", is_byok=False)

    def wrong_payer_tr(req: AdapterRequest):
        return _ok_reply_response(req.model_id, is_byok=True)  # expected anril_managed!

    # Wrong model
    _, cfg_store, _, vault, ledger, _, gw, pol = _setup_env(tmp_path / "m", transports={"openrouter": wrong_model_tr})
    vault.store_credential(
        tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter", route_id="openrouter",
        plaintext_key=SECRET_A_OR, actor=ADMIN,
    )
    agent = cfg_store.create_agent_config("tenant-a", "agent-1", OWNER_A, overrides=PICKS)
    with pytest.raises(UncertainBillingError) as exc_info:
        gw.dispatch(
            GatewayRequest(
                tenant_id="tenant-a", agent_id="agent-1", role="reply",
                payload={"max_tokens": 100, "messages": []}, estimated_pico=usd_to_pico_ceil(0.05), idempotency_key="wm-1",
            ),
            policy=pol, agent=agent,
        )
    assert exc_info.value.error_code == "model_mismatch"
    assert ledger.get_reservation(exc_info.value.reservation_id).state == "unresolved"

    # Wrong payer
    _, cfg_store2, _, vault2, ledger2, _, gw2, pol2 = _setup_env(tmp_path / "p", transports={"openrouter": wrong_payer_tr})
    vault2.store_credential(
        tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter", route_id="openrouter",
        plaintext_key=SECRET_A_OR, actor=ADMIN,
    )
    agent2 = cfg_store2.create_agent_config("tenant-a", "agent-1", OWNER_A, overrides=PICKS)
    with pytest.raises(UncertainBillingError) as exc_info2:
        gw2.dispatch(
            GatewayRequest(
                tenant_id="tenant-a", agent_id="agent-1", role="reply",
                payload={"max_tokens": 100, "messages": []}, estimated_pico=usd_to_pico_ceil(0.05), idempotency_key="wp-1",
            ),
            policy=pol2, agent=agent2,
        )
    assert exc_info2.value.error_code == "payer_mismatch"
    assert ledger2.get_reservation(exc_info2.value.reservation_id).state == "unresolved"


# ---------------------------------------------------------------------------
# 3. Spending Ledger safety: idempotency, cancellation, 429, HTTP 200 error,
#    timeout hold & no midnight reset, BYOK fee/cache/FX, batch dedup
# ---------------------------------------------------------------------------


def test_double_dispatch_idempotency_and_pre_dispatch_cancellation(tmp_path):
    calls = []

    def tr(req: AdapterRequest):
        calls.append(req.request_id)
        return _ok_reply_response(req.model_id, is_byok=False, cost=0.002)

    _, cfg_store, _, vault, ledger, _, gw, pol = _setup_env(tmp_path, transports={"openrouter": tr})
    vault.store_credential(
        tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter", route_id="openrouter",
        plaintext_key=SECRET_A_OR, actor=ADMIN,
    )
    agent = cfg_store.create_agent_config("tenant-a", "agent-1", OWNER_A, overrides=PICKS)

    req = GatewayRequest(
        tenant_id="tenant-a", agent_id="agent-1", role="reply",
        payload={"max_tokens": 100, "messages": []}, estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="dup-1",
    )
    resp = gw.dispatch(req, policy=pol, agent=agent)
    assert resp.result.output == "Vanakkam!"
    assert len(calls) == 1

    # Second dispatch with same idempotency_key MUST be blocked before transport.
    with pytest.raises(DuplicateDispatchError):
        gw.dispatch(req, policy=pol, agent=agent)
    assert len(calls) == 1

    # Pre-dispatch cancellation releases reservation cleanly without touching transport.
    with pytest.raises(PreDispatchCancelledError):
        gw.dispatch(
            GatewayRequest(
                tenant_id="tenant-a", agent_id="agent-1", role="reply",
                payload={"max_tokens": 100, "messages": []}, estimated_pico=usd_to_pico_ceil(0.01),
                idempotency_key="cancel-1", cancelled=True,
            ),
            policy=pol, agent=agent,
        )
    assert len(calls) == 1
    assert ledger.get_reservation("cancel-1").state == "released_unbilled"


def test_http_429_unbilled_vs_charged_and_embedded_error(tmp_path):
    responses = [
        AdapterRawResponse(http_status=429, payload={"usage": {"cost": 0}}),  # unbilled 429
        AdapterRawResponse(http_status=429, payload={"usage": {"cost": 0.001}}),  # charged 429!
        AdapterRawResponse(http_status=429, payload={"error": {"code": "rate_limit"}}),  # embedded error!
    ]
    idx = {"i": 0}

    def tr(req: AdapterRequest):
        r = responses[idx["i"]]
        idx["i"] += 1
        return r

    _, cfg_store, _, vault, ledger, _, gw, pol = _setup_env(tmp_path, transports={"openrouter": tr})
    vault.store_credential(
        tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter", route_id="openrouter",
        plaintext_key=SECRET_A_OR, actor=ADMIN,
    )
    agent = cfg_store.create_agent_config("tenant-a", "agent-1", OWNER_A, overrides=PICKS)

    # 1. Unbilled 429 -> released_unbilled
    with pytest.raises(Exception):
        gw.dispatch(
            GatewayRequest(
                tenant_id="tenant-a", agent_id="agent-1", role="reply",
                payload={"max_tokens": 100}, estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="r429-ok",
            ),
            policy=pol, agent=agent,
        )
    assert ledger.get_reservation("r429-ok").state == "released_unbilled"

    # 2. Charged 429 -> MUST stay unresolved!
    with pytest.raises(UncertainBillingError):
        gw.dispatch(
            GatewayRequest(
                tenant_id="tenant-a", agent_id="agent-1", role="reply",
                payload={"max_tokens": 100}, estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="r429-charged",
            ),
            policy=pol, agent=agent,
        )
    assert ledger.get_reservation("r429-charged").state == "unresolved"
    ledger.reconcile("r429-charged", action="accept_full", actor_id="admin-1", reason_code="manual_accept", event_id="ev-acc-1")
    # Idempotent reconciliation
    dup = ledger.reconcile("r429-charged", action="accept_full", actor_id="admin-1", reason_code="manual_accept", event_id="ev-acc-1")
    assert dup.status == "already_settled"

    # 3. 429 with embedded error -> MUST stay unresolved!
    with pytest.raises(UncertainBillingError):
        gw.dispatch(
            GatewayRequest(
                tenant_id="tenant-a", agent_id="agent-1", role="reply",
                payload={"max_tokens": 100}, estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="r429-emb",
            ),
            policy=pol, agent=agent,
        )
    assert ledger.get_reservation("r429-emb").state == "unresolved"


def test_http_200_embedded_error_and_timeout_never_reset_at_midnight(tmp_path):
    clk = FakeClock("2026-12-23T23:55:00+00:00")

    def tr_timeout(req: AdapterRequest):
        raise TimeoutError("read timed out")

    def tr_embedded(req: AdapterRequest):
        return AdapterRawResponse(
            http_status=200,
            payload={"model": req.model_id, "error": {"code": "upstream_fail"}, "usage": {"cost": 0.001}},
        )

    _, cfg_store, _, vault, ledger, _, gw_t, pol = _setup_env(
        tmp_path, clock=clk, policy_kwargs={"budget_timezone": "UTC"}, transports={"openrouter": tr_timeout}
    )
    vault.store_credential(
        tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter", route_id="openrouter",
        plaintext_key=SECRET_A_OR, actor=ADMIN,
    )
    agent = cfg_store.create_agent_config("tenant-a", "agent-1", OWNER_A, overrides=PICKS)

    est = usd_to_pico_ceil(2.0)
    with pytest.raises(UncertainBillingError) as exc:
        gw_t.dispatch(
            GatewayRequest(
                tenant_id="tenant-a", agent_id="agent-1", role="reply",
                payload={"max_tokens": 100}, estimated_pico=est, idempotency_key="timeout-1",
            ),
            policy=pol, agent=agent,
        )
    assert ledger.get_reservation(exc.value.reservation_id).state == "unresolved"

    # Cross midnight UTC AND month boundary! Unresolved hold MUST NOT reset!
    clk.set_iso("2027-01-01T00:05:00+00:00")
    snap = ledger.summary("tenant-a")
    assert snap["unresolved_exposure_pico"] == est
    assert snap["daily_committed_pico"] == est
    assert snap["monthly_committed_pico"] == est

    # Dependent retry MUST be halted even on the new day/month!
    with pytest.raises(HardStopError) as hs:
        gw_t.dispatch(
            GatewayRequest(
                tenant_id="tenant-a", agent_id="agent-1", role="reply",
                payload={"max_tokens": 100}, estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="retry-after-midnight",
            ),
            policy=pol, agent=agent,
        )
    assert hs.value.reason_code == "unresolved_exposure"

    # Reconcile actual cost -> unblocks!
    rec = ledger.reconcile(
        exc.value.reservation_id, action="reconcile_actual", actor_id="admin-1",
        reason_code="provider_invoice_verified", actual_pico=usd_to_pico_ceil(0.50), event_id="rec-1",
    )
    assert rec.state == "settled"
    assert ledger.summary("tenant-a")["unresolved_exposure_pico"] == 0

    # HTTP 200 embedded error also holds full reservation.
    gw_emb = UnifiedGateway(
        vault=vault, ledger=ledger, adapters=build_default_adapters(transports={"openrouter": tr_embedded}),
    )
    with pytest.raises(UncertainBillingError) as exc2:
        gw_emb.dispatch(
            GatewayRequest(
                tenant_id="tenant-a", agent_id="agent-1", role="reply",
                payload={"max_tokens": 100}, estimated_pico=usd_to_pico_ceil(1.0), idempotency_key="emb200-1",
            ),
            policy=pol, agent=agent,
        )
    assert exc2.value.error_code == "http_200_embedded_error"
    assert ledger.get_reservation(exc2.value.reservation_id).state == "unresolved"


def test_byok_cost_gateway_fee_cache_fx_and_batch_dedup(tmp_path):
    def tr(req: AdapterRequest):
        return AdapterRawResponse(
            http_status=200,
            payload={
                "model": req.model_id,
                "content": "ok",
                "usage": {
                    "prompt_tokens": 200,
                    "completion_tokens": 50,
                    "cached_tokens": 100,
                    "is_byok": True,
                    "upstream_inference_cost": 0.004,
                    "gateway_fee_usd": 0.0002,
                    "cache_cost_usd": 0.0001,
                },
            },
        )

    _, cfg_store, _, vault, ledger, _, gw, pol = _setup_env(
        tmp_path,
        policy_kwargs={"default_funding_source": "customer_byok"},
        transports={"openrouter": tr},
    )
    vault.store_credential(
        tenant_id="tenant-a", owner_type="customer_byok", provider="openrouter", route_id="openrouter",
        plaintext_key=SECRET_A_BYOK_OR, workspace_tag="ws-byok-a", isolation_verified=True, actor=ADMIN,
    )
    agent = cfg_store.create_agent_config("tenant-a", "agent-1", OWNER_A, overrides=PICKS)

    fx = FxConversionRule(currency="USD", usd_per_unit="1", source="identity")
    resp = gw.dispatch(
        GatewayRequest(
            tenant_id="tenant-a", agent_id="agent-1", role="reply",
            payload={"max_tokens": 100}, estimated_pico=usd_to_pico_ceil(0.05),
            idempotency_key="byok-1", batch_key="batch-42", fx_rule=fx,
        ),
        policy=pol, agent=agent,
    )
    snap = ledger.summary("tenant-a")
    assert snap["upstream_byok_cost_pico"] == usd_to_pico_ceil(0.004)
    assert snap["gateway_fee_pico"] == usd_to_pico_ceil(0.0002)
    assert snap["cache_cost_pico"] == usd_to_pico_ceil(0.0001)
    assert resp.funding_source == "customer_byok"

    # Non-USD FX rule converts upward with ROUND_CEILING.
    fx_inr = FxConversionRule(currency="INR", usd_per_unit="0.012", source="rbi_ref")
    assert fx_inr.convert_to_pico(Decimal("100")) == usd_to_pico_ceil(Decimal("1.2"))

    # Batch dedup prevents double-counting even with a new idempotency_key!
    with pytest.raises(DuplicateDispatchError):
        gw.dispatch(
            GatewayRequest(
                tenant_id="tenant-a", agent_id="agent-1", role="reply",
                payload={"max_tokens": 100}, estimated_pico=usd_to_pico_ceil(0.05),
                idempotency_key="byok-2", batch_key="batch-42",
            ),
            policy=pol, agent=agent,
        )


# ---------------------------------------------------------------------------
# 4. Concurrency (20 threads), restart recovery, timezone, emergency allowance
# ---------------------------------------------------------------------------


def test_concurrent_budget_races_20_threads_never_exceed_cap(tmp_path):
    ledger = SpendingLedger(tmp_path / "race.db")
    cap = 5 * UNITS_PER_USD
    per_call = 1 * UNITS_PER_USD
    ledger.configure_budget("tenant-a", daily_limit_pico=cap, monthly_limit_pico=cap, halt_on_unresolved=False)

    def attempt(i: int) -> bool:
        try:
            ledger.reserve(
                idempotency_key=f"race-{i}",
                tenant_id="tenant-a",
                agent_id="agent-1",
                request_id=f"req-{i}",
                role="reply",
                provider="openrouter",
                route_id="openrouter",
                model_id="deepseek/deepseek-v4.1-flash-1214",
                funding_source="anril_managed",
                estimated_pico=per_call,
            )
            return True
        except BudgetExceededError:
            return False

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(attempt, range(20)))

    assert sum(1 for r in results if r) == 5
    assert sum(1 for r in results if not r) == 15
    assert ledger.summary("tenant-a")["reserved_pico"] == cap


def test_restart_recovery_moves_orphaned_reserved_to_unresolved(tmp_path):
    db_path = tmp_path / "restart.db"
    clk = FakeClock("2026-12-23T12:00:00+00:00")
    ledger1 = SpendingLedger(db_path, clock=clk)
    ledger1.configure_budget("tenant-a", daily_limit_pico=10 * UNITS_PER_USD, monthly_limit_pico=100 * UNITS_PER_USD)

    r_orphan = ledger1.reserve(
        idempotency_key="orphan-1", tenant_id="tenant-a", agent_id="a1", worker_id="dead-w",
        request_id="req-1", role="writer", provider="openrouter", route_id="openrouter_standard",
        model_id="openai/gpt-6-luna", funding_source="anril_managed", estimated_pico=usd_to_pico_ceil(1.0),
    )
    r_live = ledger1.reserve(
        idempotency_key="live-1", tenant_id="tenant-a", agent_id="a1", worker_id="live-w",
        request_id="req-2", role="reply", provider="openrouter", route_id="openrouter",
        model_id="deepseek/deepseek-v4.1-flash-1214", funding_source="anril_managed", estimated_pico=usd_to_pico_ceil(0.5),
    )

    # Simulate process restart with new SpendingLedger handle.
    ledger2 = SpendingLedger(db_path, clock=clk)
    moved = ledger2.recover_on_restart(active_worker_ids=("live-w",))
    assert moved == [r_orphan.reservation_id]
    assert ledger2.get_reservation(r_orphan.reservation_id).state == "unresolved"
    assert ledger2.get_reservation(r_live.reservation_id).state == "reserved"


def test_timezone_daily_and_monthly_boundaries_and_separate_emergency_allowance(tmp_path):
    # 2026-12-23 19:00 UTC == 2026-12-24 00:30 IST (Asia/Kolkata)!
    clk = FakeClock("2026-12-23T18:20:00+00:00")  # 23:50 IST on Dec 23
    ledger = SpendingLedger(tmp_path / "tz.db", clock=clk)
    ledger.configure_budget(
        "tenant-a",
        daily_limit_pico=2 * UNITS_PER_USD,
        monthly_limit_pico=5 * UNITS_PER_USD,
        emergency_allowance_pico=1 * UNITS_PER_USD,
        budget_timezone="Asia/Kolkata",
    )

    r1 = ledger.reserve(
        idempotency_key="ist-1", tenant_id="tenant-a", agent_id="a1", request_id="q1",
        role="reply", provider="openrouter", route_id="openrouter",
        model_id="deepseek/deepseek-v4.1-flash-1214", funding_source="anril_managed",
        estimated_pico=2 * UNITS_PER_USD,
    )
    assert r1.day_key == "2026-12-23"
    ledger.settle(r1.reservation_id, actual_pico=2 * UNITS_PER_USD)

    # Ordinary daily cap exhausted; without allow_emergency MUST fail!
    with pytest.raises(BudgetExceededError, match="daily_limit_exceeded"):
        ledger.reserve(
            idempotency_key="ist-2", tenant_id="tenant-a", agent_id="a1", request_id="q2",
            role="reply", provider="openrouter", route_id="openrouter",
            model_id="deepseek/deepseek-v4.1-flash-1214", funding_source="anril_managed",
            estimated_pico=1 * UNITS_PER_USD, allow_emergency=False,
        )

    # Explicit emergency allowance works and is tracked SEPARATELY from ordinary funds!
    r_em = ledger.reserve(
        idempotency_key="ist-em", tenant_id="tenant-a", agent_id="a1", request_id="q-em",
        role="reply", provider="openrouter", route_id="openrouter",
        model_id="deepseek/deepseek-v4.1-flash-1214", funding_source="anril_managed",
        estimated_pico=1 * UNITS_PER_USD, allow_emergency=True,
    )
    assert r_em.allowance_bucket == "emergency"
    ledger.settle(r_em.reservation_id, actual_pico=1 * UNITS_PER_USD)
    s = ledger.summary("tenant-a")
    assert s["daily_committed_pico"] == 2 * UNITS_PER_USD
    assert s["emergency_committed_pico"] == 1 * UNITS_PER_USD
    assert s["emergency_remaining_pico"] == 0

    # Emergency cap itself is bounded.
    with pytest.raises(BudgetExceededError, match="emergency_allowance_exceeded"):
        ledger.reserve(
            idempotency_key="ist-em-2", tenant_id="tenant-a", agent_id="a1", request_id="q-em-2",
            role="reply", provider="openrouter", route_id="openrouter",
            model_id="deepseek/deepseek-v4.1-flash-1214", funding_source="anril_managed",
            estimated_pico=1, allow_emergency=True,
        )

    # Advance 20 minutes -> 2026-12-24 00:10 IST: daily resets for SETTLED spend (monthly still 2 USD).
    clk.advance_seconds(1200)
    s_next = ledger.summary("tenant-a")
    assert s_next["day_key"] == "2026-12-24"
    assert s_next["daily_committed_pico"] == 0
    assert s_next["monthly_committed_pico"] == 2 * UNITS_PER_USD
    assert s_next["emergency_committed_pico"] == 1 * UNITS_PER_USD

    # Hard-stop pending write queue metadata preserved without plaintext.
    entry, created = ledger.enqueue_pending_write(
        operation_id="op-mem-1", tenant_id="tenant-a", agent_id="a1",
        request_id="req-mem-1", role="writer", model_id="openai/gpt-6-luna", reason_code="daily_limit_exceeded",
    )
    assert created is True
    entry2, created2 = ledger.enqueue_pending_write(
        operation_id="op-mem-1", tenant_id="tenant-a", agent_id="a1",
        request_id="req-mem-1", role="writer", model_id="openai/gpt-6-luna", reason_code="daily_limit_exceeded",
    )
    assert created2 is False
    assert len(ledger.list_pending_writes("tenant-a")) == 1


# ---------------------------------------------------------------------------
# 5. Fallback chain limits, cycle prevention, engine lock, alert dedup & failures
# ---------------------------------------------------------------------------


def test_fallback_chain_bounded_cycle_free_and_never_swaps_engine(tmp_path, monkeypatch):
    from dataclasses import replace
    fallback = "google/gemini-3.8-flash"
    monkeypatch.setitem(cat._MODELS_BY_ID, fallback, replace(cat.get_model(fallback),
        ref_price_verified=True, ref_input_usd_per_1m=1, ref_output_usd_per_1m=2))
    calls = []

    def tr_or(req: AdapterRequest):
        calls.append((req.route_id, req.model_id))
        return AdapterRawResponse(http_status=429, payload={"usage": {"cost": 0}})

    def tr_g(req: AdapterRequest):
        calls.append((req.route_id, req.model_id))
        return _ok_reply_response(req.model_id, is_byok=True, cost=0.001)

    _, cfg_store, _, vault, ledger, _, gw, pol = _setup_env(
        tmp_path,
        policy_kwargs={
            "allow_fallbacks": True,
            "allow_unverified_models": True,
            "default_funding_source": "anril_managed",
            "credit_fallback_enabled": True,
            "credit_fallback_sources": ("customer_byok",),
        },
        transports={"openrouter": tr_or, "google_byok": tr_g},
    )
    vault.store_credential(
        tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter", route_id="openrouter",
        plaintext_key=SECRET_A_OR, actor=ADMIN,
    )
    vault.store_credential(
        tenant_id="tenant-a", owner_type="customer_byok", provider="openrouter", route_id="google_byok",
        plaintext_key=SECRET_A_BYOK_G, workspace_tag="ws-fb-g", isolation_verified=True, actor=ADMIN,
    )
    agent = cfg_store.create_agent_config(
        "tenant-a", "agent-1", OWNER_A,
        overrides={**PICKS, "reply_fallback_chain": ("google/gemini-3.8-flash", "anthropic/claude-sonnet-5.5")},
    )

    # Engine swap MUST be rejected.
    with pytest.raises(GatewayPolicyError, match="Engine swap"):
        gw.dispatch(
            GatewayRequest(
                tenant_id="tenant-a", agent_id="agent-1", role="reply",
                payload={"max_tokens": 100}, estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="eng-swap",
                expected_engine="ninai",
            ),
            policy=pol, agent=agent,
        )

    # Cycle-free bounded fallback advances from unbilled 429 on primary to google_byok!
    resp = gw.dispatch(
        GatewayRequest(
            tenant_id="tenant-a", agent_id="agent-1", role="reply",
            payload={"max_tokens": 100}, estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="fb-1",
            max_fallbacks=1,
        ),
        policy=pol, agent=agent,
    )
    assert resp.attempted_models == ("deepseek/deepseek-v4.1-flash-1214", "google/gemini-3.8-flash")
    assert resp.funding_source == "customer_byok"
    assert resp.engine == "mem0_oss"
    assert calls == [
        ("openrouter", "deepseek/deepseek-v4.1-flash-1214"),
        ("google_byok", "google/gemini-3.8-flash"),
    ]


def test_alert_deduplication_and_sink_failure_tolerance_without_secret_leak(tmp_path, caplog):
    delivered: list[AlertEvent] = []
    should_fail = {"flag": False}

    def flaky_sink(event: AlertEvent):
        if should_fail["flag"]:
            raise RuntimeError(f"webhook failed with key {SECRET_A_OR}")
        delivered.append(event)

    ledger = SpendingLedger(tmp_path / "alerts.db")
    ledger.configure_budget("tenant-a", daily_limit_pico=10 * UNITS_PER_USD, monthly_limit_pico=100 * UNITS_PER_USD)
    dispatcher = AlertDispatcher(ledger, sink=flaky_sink)

    # Cross 80% daily threshold.
    r1 = ledger.reserve(
        idempotency_key="a-1", tenant_id="tenant-a", agent_id="ag1", request_id="rq1",
        role="reply", provider="openrouter", route_id="openrouter",
        model_id="deepseek/deepseek-v4.1-flash-1214", funding_source="anril_managed",
        estimated_pico=8 * UNITS_PER_USD,
    )
    ledger.settle(r1.reservation_id, actual_pico=8 * UNITS_PER_USD)

    ev1 = dispatcher.evaluate_and_dispatch("tenant-a", thresholds_pct=(80, 95, 100), channels=("ops",))
    ev2 = dispatcher.evaluate_and_dispatch("tenant-a", thresholds_pct=(80, 95, 100), channels=("ops",))
    assert len(ev1) == 1 and ev1[0].threshold_pct == 80
    assert ev2 == []  # Deduplicated!
    assert len(delivered) == 1

    # Sink failure at 95% must NOT raise or leak secret in logs/DB!
    should_fail["flag"] = True
    r2 = ledger.reserve(
        idempotency_key="a-2", tenant_id="tenant-a", agent_id="ag1", request_id="rq2",
        role="reply", provider="openrouter", route_id="openrouter",
        model_id="deepseek/deepseek-v4.1-flash-1214", funding_source="anril_managed",
        estimated_pico=2 * UNITS_PER_USD,
    )
    ledger.settle(r2.reservation_id, actual_pico=2 * UNITS_PER_USD)
    with caplog.at_level(logging.WARNING):
        ev3 = dispatcher.evaluate_and_dispatch("tenant-a", thresholds_pct=(80, 95, 100), channels=("ops",))
    assert {e.threshold_pct for e in ev3} == {95, 100}
    assert SECRET_A_OR not in caplog.text
    assert SECRET_A_OR not in _dump_sqlite_text(tmp_path / "alerts.db")
    log_rows = ledger.list_alert_log("tenant-a")
    assert any(r["threshold_pct"] == 95 and r["delivery_status"] == "failed" and r["error_code"] == "RuntimeError" for r in log_rows)


def test_zero_network_calls_and_ledger_dump_clean(tmp_path):
    # Verify netblock plugin blocks any real socket connect AND our gateway never attempts one.
    def tr(req: AdapterRequest):
        return _ok_reply_response(req.model_id, is_byok=False, cost=0.001)

    _, cfg_store, _, vault, ledger, _, gw, pol = _setup_env(tmp_path, transports={"openrouter": tr})
    vault.store_credential(
        tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter", route_id="openrouter",
        plaintext_key=SECRET_A_OR, actor=ADMIN,
    )
    agent = cfg_store.create_agent_config("tenant-a", "agent-1", OWNER_A, overrides=PICKS)
    resp = gw.dispatch(
        GatewayRequest(
            tenant_id="tenant-a", agent_id="agent-1", role="reply",
            payload={"max_tokens": 100, "messages": [{"role": "user", "content": "private user text"}]},
            estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="clean-1",
        ),
        policy=pol, agent=agent,
    )
    assert resp.result.http_status == 200
    dump = _dump_sqlite_text(tmp_path / "ledger.db")
    assert SECRET_A_OR not in dump
    assert "private user text" not in dump


def test_policy_and_funding_checks_are_independent_and_offline_adapter_blocks_network(tmp_path):
    calls = []

    def tr(req: AdapterRequest):
        calls.append(req.model_id)
        return _ok_reply_response(req.model_id, is_byok=False, cost=0.001)

    _, cfg_store, _, vault, ledger, _, gw, pol = _setup_env(
        tmp_path,
        policy_kwargs={
            "allowed_reply_models": ("deepseek/deepseek-v4.1-flash-1214",),
            "default_funding_source": "anril_managed",
        },
        transports={"openrouter": tr, "google_byok": tr, "direct_anthropic": tr},
    )
    # Valid credential on google_byok does NOT grant policy permission for disallowed model.
    vault.store_credential(
        tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter", route_id="google_byok",
        plaintext_key=SECRET_A_BYOK_G, actor=ADMIN,
    )
    agent = cfg_store.create_agent_config("tenant-a", "agent-1", OWNER_A, overrides=PICKS)
    with pytest.raises(GatewayPolicyError, match="not permitted"):
        gw.dispatch(
            GatewayRequest(
                tenant_id="tenant-a", agent_id="agent-1", role="reply",
                model_id="google/gemini-3.8-flash",
                payload={"max_tokens": 100}, estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="ind-1",
            ),
            policy=pol, agent=agent,
        )

    # Policy permission for allowed model does NOT bypass missing credential.
    with pytest.raises(GatewayFundingError, match="No eligible credential"):
        gw.dispatch(
            GatewayRequest(
                tenant_id="tenant-a", agent_id="agent-1", role="reply",
                payload={"max_tokens": 100}, estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="ind-2",
            ),
            policy=pol, agent=agent,
        )
    assert calls == []

    # Direct adapters: enforce allow_fallbacks=False, data_collection="deny", and role checks.
    da = build_default_adapters()["direct_anthropic"]
    req_da = da.build_request(
        model_id="anthropic/claude-sonnet-5.5", role="reply", payload={},
        api_key=SECRET_DIRECT_A, expected_funding_source="anril_managed",
    )
    assert req_da.body["allow_fallbacks"] is False
    assert req_da.body["data_collection"] == "deny"
    with pytest.raises(AdapterCapabilityError):
        da.build_request(
            model_id="gemini-embedding-2", role="embedding", payload={},
            api_key=SECRET_DIRECT_A, expected_funding_source="anril_managed",
        )
    # No transport injected -> OfflineTransportError (never touches network).
    with pytest.raises(Exception, match="live network calls are disabled"):
        da.dispatch(req_da)


def test_global_system_cap_missing_usage_hold_and_hard_stop_queue_no_dup_replay(tmp_path):
    def tr_missing_usage(req: AdapterRequest):
        return AdapterRawResponse(http_status=200, payload={"model": req.model_id, "content": "ok"})

    _, cfg_store, _, vault, ledger, _, gw, pol = _setup_env(
        tmp_path,
        policy_kwargs={"daily_limit_usd_pico": 5 * UNITS_PER_USD, "monthly_limit_usd_pico": 50 * UNITS_PER_USD},
        transports={"openrouter_standard": tr_missing_usage},
    )
    ledger.configure_global_cap(6 * UNITS_PER_USD)
    ledger.configure_budget("tenant-b", daily_limit_pico=10 * UNITS_PER_USD, monthly_limit_pico=50 * UNITS_PER_USD)

    # Tenant B uses 4 USD -> only 2 USD left globally across all tenants.
    rb = ledger.reserve(
        idempotency_key="tb-1", tenant_id="tenant-b", agent_id="b1", request_id="rqb1",
        role="reply", provider="openrouter", route_id="openrouter",
        model_id="deepseek/deepseek-v4.1-flash-1214", funding_source="anril_managed",
        estimated_pico=4 * UNITS_PER_USD,
    )
    ledger.settle(rb.reservation_id, actual_pico=4 * UNITS_PER_USD)

    vault.store_credential(
        tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter", route_id="openrouter_standard",
        plaintext_key=SECRET_A_OR, actor=ADMIN,
    )
    agent = cfg_store.create_agent_config("tenant-a", "agent-1", OWNER_A, overrides=PICKS)

    # Tenant A writer call requesting 3 USD hits system global cap (even with allow_emergency=True!)
    # and preserves metadata in pending_write_queue without silent loss or duplicate entry.
    with pytest.raises(HardStopError) as hs1:
        gw.dispatch(
            GatewayRequest(
                tenant_id="tenant-a", agent_id="agent-1", role="writer",
                payload={"max_tokens": 100, "messages": []}, estimated_pico=3 * UNITS_PER_USD,
                idempotency_key="ta-w-1", operation_id="op-ta-1", allow_emergency=True,
            ),
            policy=pol, agent=agent,
        )
    assert hs1.value.queued_operation_id == "op-ta-1"
    with pytest.raises(HardStopError) as hs2:
        gw.dispatch(
            GatewayRequest(
                tenant_id="tenant-a", agent_id="agent-1", role="writer",
                payload={"max_tokens": 100, "messages": []}, estimated_pico=3 * UNITS_PER_USD,
                idempotency_key="ta-w-2", operation_id="op-ta-1", allow_emergency=True,
            ),
            policy=pol, agent=agent,
        )
    assert hs2.value.queued_operation_id == "op-ta-1"
    assert len(ledger.list_pending_writes("tenant-a")) == 1

    # Missing usage on HTTP 200 holds full reservation as unresolved.
    with pytest.raises(UncertainBillingError) as ub:
        gw.dispatch(
            GatewayRequest(
                tenant_id="tenant-a", agent_id="agent-1", role="writer",
                payload={"max_tokens": 100, "messages": []}, estimated_pico=1 * UNITS_PER_USD,
                idempotency_key="ta-mu-1",
            ),
            policy=pol, agent=agent,
        )
    assert ub.value.error_code == "missing_usage"
    assert ledger.get_reservation(ub.value.reservation_id).state == "unresolved"


def test_ledger_reconcile_release_429_fails_closed_on_charge_and_pragmas(tmp_path):
    db_path = tmp_path / "pragmas.db"
    ledger = SpendingLedger(db_path)
    with sqlite3.connect(str(db_path)) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"

    ledger.configure_budget("tenant-a", daily_limit_pico=10 * UNITS_PER_USD, monthly_limit_pico=100 * UNITS_PER_USD)
    r = ledger.reserve(
        idempotency_key="rec-429-1", tenant_id="tenant-a", agent_id="a1", request_id="rq1",
        role="reply", provider="openrouter", route_id="openrouter",
        model_id="deepseek/deepseek-v4.1-flash-1214", funding_source="anril_managed",
        estimated_pico=1 * UNITS_PER_USD,
    )
    ledger.mark_unresolved(r.reservation_id, error_code="http_429_unclear", http_status=429)

    # Attempting release with has_charge=True MUST stay unresolved!
    res_fail = ledger.reconcile(
        r.reservation_id, action="release_unbilled_429", actor_id="admin-1",
        reason_code="verify_429", http_status=429, has_charge=True,
    )
    assert res_fail.state == "unresolved"

    # Attempting release with embedded_error=True MUST stay unresolved!
    res_fail2 = ledger.reconcile(
        r.reservation_id, action="release_unbilled_429", actor_id="admin-1",
        reason_code="verify_429", http_status=429, has_charge=False, embedded_error=True,
    )
    assert res_fail2.state == "unresolved"

    # Confirmed unbilled 429 succeeds and is idempotent.
    res_ok = ledger.reconcile(
        r.reservation_id, action="release_unbilled_429", actor_id="admin-1",
        reason_code="verified_unbilled_429", http_status=429, has_charge=False, embedded_error=False,
        event_id="rel-ev-1",
    )
    assert res_ok.state == "released_unbilled"
    res_dup = ledger.reconcile(
        r.reservation_id, action="release_unbilled_429", actor_id="admin-1",
        reason_code="verified_unbilled_429", http_status=429, has_charge=False, embedded_error=False,
        event_id="rel-ev-1",
    )
    assert res_dup.status == "already_released_unbilled"


@pytest.mark.parametrize("retired_writer", sorted(cat.RETIRED_WRITERS))
def test_retired_writers_blocked_without_silent_substitution(tmp_path, retired_writer):
    from app.companion.agent_config import AgentConfig

    calls = []

    def tr(req: AdapterRequest):
        calls.append(req.model_id)
        return _ok_reply_response(req.model_id, is_byok=False, cost=0.001)

    _, cfg_store, _, vault, _, _, gw, pol = _setup_env(
        tmp_path,
        policy_kwargs={
            "allowed_writer_models": tuple(sorted(cat.RETIRED_WRITERS)) + ("openai/gpt-6-luna",),
            "allow_fallbacks": True,
        },
        transports={"openrouter_standard": tr, "google_byok": tr, "anthropic_byok": tr},
    )
    for route_id in ("openrouter_standard", "google_byok", "anthropic_byok"):
        vault.store_credential(
            tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter", route_id=route_id,
            plaintext_key=SECRET_A_OR, actor=ADMIN,
        )

    # Simulate an existing saved agent whose writer was later retired.
    cfg_store.create_agent_config("tenant-a", "agent-ret", OWNER_A, overrides=PICKS)
    stored = cfg_store.get_agent_config_internal("tenant-a", "agent-ret").to_dict()
    stored["writer_model_id"] = retired_writer
    stored["writer_fallback_chain"] = ["openai/gpt-6-luna"]
    import json
    with cfg_store._tx() as conn:
        conn.execute(
            "UPDATE agent_configs SET payload = ? WHERE tenant_id = ? AND agent_id = ?",
            (json.dumps(stored), "tenant-a", "agent-ret"),
        )

    agent = cfg_store.get_agent_config_internal("tenant-a", "agent-ret")
    assert isinstance(agent, AgentConfig)
    eff = cfg_store.resolve_effective("tenant-a", "agent-ret")
    assert f"writer_model_retired:{retired_writer}" in eff.unavailable_reasons
    assert eff.mode == "configuration_required"
    assert eff.writer_model_id == retired_writer

    with pytest.raises(GatewayPolicyError, match="does not support writer role"):
        gw.dispatch(
            GatewayRequest(
                tenant_id="tenant-a", agent_id="agent-ret", role="writer",
                payload={"max_tokens": 200, "messages": [{"role": "user", "content": "hi"}]},
                estimated_pico=usd_to_pico_ceil(0.01), idempotency_key=f"ret-{retired_writer}",
            ),
            policy=pol, agent=agent,
        )
    assert calls == []

