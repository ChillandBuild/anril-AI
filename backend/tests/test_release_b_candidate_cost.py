"""No provider network calls. Exercise dispatch with a more costly fallback."""
from dataclasses import replace

import pytest

from app.companion import config_catalog as catalog
from app.companion.gateway import AdapterRawResponse, GatewayRequest, HardStopError
from app.companion.release_b_engines.contract import ProviderCallBlocked
from app.companion.release_b_engines.provider_calls import reservation_bound_pico
from tests.test_release_b_gateway import ADMIN, OWNER_A, SECRET_A_OR, _setup_env, _ok_reply_response


# The three things somebody must pick for an agent (no default fills them).
PICKS = {"engine": "mem0_oss", "writer_model_id": "openai/gpt-6-luna",
         "reply_model_id": "deepseek/deepseek-v4.1-flash-1214"}


def test_unverified_nonempty_price_cannot_fund_a_writer():
    with pytest.raises(ProviderCallBlocked, match="verified"):
        reservation_bound_pico("meta/muse-ember-1.1", role="writer", input_text="hi", max_output_tokens=100)


@pytest.mark.parametrize("price", ["NaN", "Infinity", "0.01", "-1"])
def test_embedding_price_cannot_undercut_provider(monkeypatch, price):
    monkeypatch.setenv("ANRIL_RELEASE_B_EMBED_USD_PER_1M", price)
    with pytest.raises(ProviderCallBlocked):
        reservation_bound_pico("gemini-embedding-2", role="embedding", input_text="hi", max_output_tokens=0)


def test_fallback_cannot_reuse_cheaper_primary_reservation(tmp_path, monkeypatch):
    calls = []
    def busy(req):
        calls.append(req.model_id)
        return AdapterRawResponse(http_status=429, payload={"usage": {"cost": 0}})

    def expensive(req):
        calls.append(req.model_id)
        return _ok_reply_response(req.model_id, is_byok=False, cost=0.0001)

    model = "openai/gpt-6-luna"
    monkeypatch.setitem(catalog._MODELS_BY_ID, model, replace(catalog.get_model(model),
        ref_price_verified=True, ref_output_usd_per_1m=100.0))
    _, cfg, _, vault, ledger, _, gw, policy = _setup_env(tmp_path,
        policy_kwargs={"allow_fallbacks": True, "daily_limit_usd_pico": 2_000_000_000},
        transports={"openrouter": busy, "openrouter_standard": expensive})
    for route in ("openrouter", "openrouter_standard"):
        vault.store_credential(tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter",
                               route_id=route, plaintext_key=SECRET_A_OR, actor=ADMIN)
    agent = cfg.create_agent_config("tenant-a", "agent-1", OWNER_A,
                                    overrides={**PICKS, "reply_fallback_chain": (model,)})
    with pytest.raises(HardStopError):
        gw.dispatch(GatewayRequest(tenant_id="tenant-a", agent_id="agent-1", role="reply",
            payload={"messages": [{"role": "user", "content": "hi"}], "max_tokens": 1000},
            estimated_pico=1_000_000_000, idempotency_key="expensive-fallback"), policy=policy, agent=agent)
    assert calls == [agent.reply_model_id]


@pytest.mark.parametrize("payload", [{}, {"max_tokens": 1, "n": 2},
                                     {"max_tokens": 1, "max_completion_tokens": 1000}])
def test_uncapped_primary_never_reaches_transport(tmp_path, payload):
    from app.companion.gateway import GatewayPolicyError
    calls = []
    _, cfg, _, vault, _, _, gw, policy = _setup_env(tmp_path, transports={"openrouter": calls.append})
    vault.store_credential(tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter",
                           route_id="openrouter", plaintext_key=SECRET_A_OR, actor=ADMIN)
    agent = cfg.create_agent_config("tenant-a", "agent-1", OWNER_A, overrides=PICKS)
    with pytest.raises(GatewayPolicyError, match="output"):
        gw.dispatch(GatewayRequest(tenant_id="tenant-a", agent_id="agent-1", role="reply",
            payload=payload, estimated_pico=1, idempotency_key="uncapped"), policy=policy, agent=agent)
    assert not calls
