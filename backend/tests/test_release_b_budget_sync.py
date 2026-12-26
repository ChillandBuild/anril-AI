"""The Operator Console limit is the limit the ledger enforces, with no manual step in between."""
from __future__ import annotations

import json

import pytest

from app.companion.agent_config import UNITS_PER_USD, AgentConfigStore
from app.companion.gateway import (AdapterRawResponse, CredentialVault, InMemorySecretBackend, SpendingLedger,
                                   UnifiedGateway, build_default_adapters)
from app.companion.gateway import budget_sync
from app.companion.release_b_engines.contract import Owner, ProviderCallBlocked
from app.companion.release_b_engines.provider_calls import GatewayProviderCalls, reservation_bound_pico
from tests.test_release_b_gateway import ADMIN, OWNER_A, FakeClock, _policy

LUNA = "openai/gpt-6-luna"


# The three things somebody must pick for an agent (no default fills them).
PICKS = {"engine": "mem0_oss", "writer_model_id": "openai/gpt-6-luna",
         "reply_model_id": "deepseek/deepseek-v4.1-flash-1214"}


def _world(tmp_path, *, daily_usd=1, monthly_usd=None, cost=0.0001):
    clock = FakeClock("2026-12-23T10:00:00+00:00")
    cfg = AgentConfigStore(tmp_path / "config.db")
    ledger = SpendingLedger(tmp_path / "ledger.db", clock=clock)
    budget_sync.attach(ledger, cfg)
    sent = []

    def transport(req):
        sent.append(req)
        return AdapterRawResponse(http_status=200, payload={
            "model": req.model_id, "content": json.dumps({"memory": []}),
            "usage": {"prompt_tokens": 50, "completion_tokens": 10, "cost": cost, "is_byok": False}})

    vault = CredentialVault(config_store=cfg, secret_backend=InMemorySecretBackend())
    vault.store_credential(tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter",
                           route_id="openrouter_standard", plaintext_key="sk-test-only-0000", actor=ADMIN)
    vault.store_credential(tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter",
                           route_id="openrouter", plaintext_key="sk-test-only-0001", actor=ADMIN)
    gw = UnifiedGateway(vault=vault, ledger=ledger, adapters=build_default_adapters(
        transports={"openrouter": transport, "openrouter_standard": transport}))
    pol = cfg.put_policy(_policy(daily_limit_usd_pico=daily_usd * UNITS_PER_USD if daily_usd is not None else None,
                                 monthly_limit_usd_pico=monthly_usd * UNITS_PER_USD if monthly_usd else None), ADMIN)
    cfg.create_agent_config("tenant-a", "agent-1", OWNER_A, overrides={**PICKS, "engine": "mem0_oss"})
    calls = GatewayProviderCalls(gw, cfg, Owner("tenant-a", "agent-1", "user-1"), engine="mem0_oss", ledger=ledger)
    return cfg, ledger, calls, sent, pol, clock


def _write(calls, key, tokens=200):
    return calls.write([{"role": "user", "content": "Naan Chennai-la irukken"}], model_id=LUNA,
                       idempotency_key=key, max_output_tokens=tokens)


def test_saved_one_dollar_policy_is_the_ledger_daily_limit(tmp_path):
    _cfg, ledger, _calls, _sent, _pol, _clock = _world(tmp_path, daily_usd=1)
    assert ledger.get_budget("tenant-a")["daily_limit_pico"] == 1 * UNITS_PER_USD


def test_lowering_and_raising_a_limit_keeps_todays_spend(tmp_path):
    cfg, ledger, calls, _sent, pol, _clock = _world(tmp_path, daily_usd=5, cost=0.01)
    _write(calls, "a")
    spent = ledger.summary("tenant-a")
    cfg.put_policy(_policy(daily_limit_usd_pico=1 * UNITS_PER_USD), ADMIN)
    assert ledger.get_budget("tenant-a")["daily_limit_pico"] == 1 * UNITS_PER_USD
    cfg.put_policy(_policy(daily_limit_usd_pico=9 * UNITS_PER_USD), ADMIN)
    after = ledger.summary("tenant-a")
    def usage(d):
        return {k: v for k, v in d.items()
                if k.endswith("_pico") and not any(w in k for w in ("limit", "remaining", "allowance", "cap"))}
    assert usage(after) == usage(spent) and any(v for v in usage(spent).values())


def test_a_policy_with_no_limits_allows_no_paid_call(tmp_path):
    _cfg, ledger, calls, sent, _pol, _clock = _world(tmp_path, daily_usd=None, monthly_usd=None)
    assert ledger.get_budget("tenant-a")["daily_limit_pico"] == 0
    with pytest.raises(ProviderCallBlocked):
        _write(calls, "a")
    assert sent == []


def test_exhausted_budget_stops_the_call_before_it_is_sent(tmp_path):
    _cfg, ledger, calls, sent, _pol, _clock = _world(tmp_path, daily_usd=1)
    huge = 10_000_000   # a reservation bound far above $1
    with pytest.raises(ProviderCallBlocked):
        _write(calls, "a", tokens=huge)
    assert sent == []


def test_ledger_edited_apart_from_policy_is_put_back_before_the_next_call(tmp_path):
    cfg, ledger, calls, _sent, _pol, _clock = _world(tmp_path, daily_usd=1)
    ledger.configure_budget("tenant-a", daily_limit_pico=500 * UNITS_PER_USD)   # a crash or hand edit
    _write(calls, "a")
    assert ledger.get_budget("tenant-a")["daily_limit_pico"] == 1 * UNITS_PER_USD


def test_restart_reconciles_every_client(tmp_path):
    cfg, ledger, _calls, _sent, _pol, _clock = _world(tmp_path, daily_usd=1)
    ledger.configure_budget("tenant-a", daily_limit_pico=7)
    ledger2 = SpendingLedger(tmp_path / "ledger.db")
    assert budget_sync.sync_all(ledger2, AgentConfigStore(tmp_path / "config.db")) == 1
    assert ledger2.get_budget("tenant-a")["daily_limit_pico"] == 1 * UNITS_PER_USD


def test_same_key_twice_is_never_sent_twice(tmp_path):
    from app.companion.release_b_engines.contract import ProviderCallUncertain
    _cfg, _ledger, calls, sent, _pol, _clock = _world(tmp_path, daily_usd=1)
    _write(calls, "same")
    with pytest.raises(ProviderCallUncertain):
        _write(calls, "same")
    assert len(sent) == 1


def test_reservation_bound_counts_tamil_bytes_and_refuses_unknown_prices(tmp_path, monkeypatch):
    tamil = "நான் சென்னையில் இருக்கிறேன்"
    assert reservation_bound_pico(LUNA, role="writer", input_text=tamil, max_output_tokens=100) > \
        reservation_bound_pico(LUNA, role="writer", input_text="x" * len(tamil), max_output_tokens=100)
    monkeypatch.delenv("ANRIL_RELEASE_B_EMBED_USD_PER_1M", raising=False)
    with pytest.raises(ProviderCallBlocked):
        reservation_bound_pico("gemini-embedding-2", role="embedding", input_text="x", max_output_tokens=0)
    with pytest.raises(ProviderCallBlocked):
        reservation_bound_pico("no/such-model", role="writer", input_text="x", max_output_tokens=10)


def test_model_change_reaches_the_outgoing_request(tmp_path):
    _cfg, _ledger, calls, sent, _pol, _clock = _world(tmp_path, daily_usd=1)
    calls.write([{"role": "user", "content": "hi"}], model_id="deepseek/deepseek-v4.1-flash-1214",
                idempotency_key="m", max_output_tokens=50)
    assert sent[-1].model_id == "deepseek/deepseek-v4.1-flash-1214"
