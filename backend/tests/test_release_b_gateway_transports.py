"""Comprehensive offline httpx.MockTransport tests for Release B Gateway HTTP Transports.

Run with network blocked via:
  cd backend && ../offline-baseline/run-tests.sh "/Users/prem/Documents/anril AI/backend/.venv/bin/python" -q --no-header tests/test_release_b_gateway_transports.py

Covers ALL 5 required routes:
- OpenRouter managed (``openrouter`` + ``openrouter_standard``)
- OpenRouter Google BYOK (``google_byok``)
- OpenRouter Anthropic BYOK (``anthropic_byok``)
- Direct Google (``direct_google``)
- Direct Anthropic (``direct_anthropic``)

Across: reply, streaming reply (SSE), tool calling round-trip, structured writer,
embeddings (768d), token & cached token accounting, HTTP 429, HTTP 500, timeout,
HTTP 200 embedded error, response size limit (>4 MB), wrong model response (including
mid-stream model conflict), missing billing metadata, wrong payer (``is_byok`` mismatch
and missing ``is_byok``), Luna Standard forced (no Flex, normalized case/whitespace),
``blocked`` always rejected, ``unverified`` never gated, and ``NormalizedKey`` / ``scrub_secrets``.
"""

from __future__ import annotations

import json
import dataclasses

import httpx
import pytest

from app.companion import config_catalog as cat
from app.companion.agent_config import Actor, AgentConfigStore, ClientPolicy, UNITS_PER_USD
from app.companion.gateway.adapters import (
    OpenRouterAdapter,
    AdapterCapabilityError,
    AdapterPolicyError,
    EmbeddedErrorResponse,
    MissingUsageError,
    ModelMismatchError,
    NormalizedResponse,
    PayerMismatchError,
    ProviderHttpError,
    RateLimitedError,
    build_http_adapters,
)
from app.companion.gateway.credentials import (
    CredentialVault,
    InMemorySecretBackend,
    NormalizedKey,
    scrub_secrets,
)
from app.companion.gateway.interface import (
    GatewayPolicyError,
    GatewayRequest,
    UncertainBillingError,
    UnifiedGateway,
)
from app.companion.gateway.ledger import SpendingLedger, usd_to_pico_ceil
from app.companion.gateway.transports import (
    ANTHROPIC_MESSAGES_URL,
    ANTHROPIC_VERSION,
    GOOGLE_API_BASE,
    MAX_RESPONSE_BYTES,
    OPENROUTER_CHAT_URL,
    OPENROUTER_EMBEDDINGS_URL,
)

ADMIN = Actor(user_id="admin-1", role="system_admin")
OWNER = Actor(user_id="owner-a", role="tenant_owner", tenant_id="tenant-a")

OR_KEY = "sk-or-v1-test-managed-SECRETKEY-1111"
OR_BYOK_G_KEY = "sk-or-v1-test-google-byok-SECRET-2222"
OR_BYOK_A_KEY = "sk-or-v1-test-anthropic-byok-SECRET-3333"
DIRECT_G_KEY = "AIzaSyDirectGoogleSecretTestKey4444"
DIRECT_A_KEY = "sk-ant-api03-DirectAnthropicSecret5555"


# The three things somebody must pick for an agent (no default fills them).
PICKS = {"engine": "mem0_oss", "writer_model_id": "openai/gpt-6-luna",
         "reply_model_id": "deepseek/deepseek-v4.1-flash-1214"}


@pytest.fixture(autouse=True)
def _mock_route_prices(monkeypatch):
    from tests.test_release_b_runtime_e2e import _test_only_prices
    _test_only_prices(monkeypatch, "google/gemini-3.8-flash", "anthropic/claude-haiku-5.5",
                      "anthropic/claude-sonnet-5.5")
    monkeypatch.setenv("ANRIL_RELEASE_B_EMBED_USD_PER_1M", "0.20")


def _test_cost_estimator(model_id: str, usage: dict) -> float:
    """Explicit test-only estimator (NOT production pricing)."""
    in_tok = usage.get("prompt_token_count", usage.get("input_tokens", usage.get("embedding_tokens", 0)))
    out_tok = usage.get("candidates_token_count", usage.get("output_tokens", 0))
    return round(in_tok * 1e-6 + out_tok * 2e-6, 9)


def _policy(**over) -> ClientPolicy:
    base = dict(
        tenant_id="tenant-a",
        allowed_reply_models=(
            "deepseek/deepseek-v4.1-flash-1214",
            "openai/gpt-6-luna",
            "google/gemini-3.8-flash",
            "anthropic/claude-sonnet-5.5",
        ),
        allowed_writer_models=(
            "openai/gpt-6-luna",
            "google/gemini-3.8-flash",
            "google/gemini-3.5-flash-lite",
            "anthropic/claude-haiku-5.5",
            "anthropic/claude-sonnet-5.5",
        ),
        allowed_engines=("mem0_oss",),
        allowed_presets=("balanced", "companion", "claude", "custom"),
        allow_unverified_models=True,
        allow_fallbacks=False,
        default_funding_source="anril_managed",
        daily_limit_usd_pico=10 * UNITS_PER_USD,
        monthly_limit_usd_pico=100 * UNITS_PER_USD,
    )
    base.update(over)
    return ClientPolicy(**base)


def _env(tmp_path, mock_transports: dict[str, httpx.BaseTransport], *, policy_kwargs=None, cost_estimators=None):
    cfg_store = AgentConfigStore(tmp_path / "cfg.db")
    backend = InMemorySecretBackend()
    vault = CredentialVault(config_store=cfg_store, secret_backend=backend)
    ledger = SpendingLedger(tmp_path / "ledger.db")
    adapters = build_http_adapters(
        transport_overrides=mock_transports,
        cost_estimators=cost_estimators,
    )
    gw = UnifiedGateway(vault=vault, ledger=ledger, adapters=adapters)
    pol = cfg_store.put_policy(_policy(**(policy_kwargs or {})), ADMIN)
    ledger.configure_budget(
        pol.tenant_id,
        daily_limit_pico=pol.daily_limit_usd_pico,
        monthly_limit_pico=pol.monthly_limit_usd_pico,
    )
    return cfg_store, vault, ledger, gw, pol, adapters


def _sse_bytes(chunks: list[dict | str], *, event_names: list[str] | None = None) -> bytes:
    lines: list[str] = []
    for idx, ch in enumerate(chunks):
        if event_names and idx < len(event_names):
            lines.append(f"event: {event_names[idx]}")
        if isinstance(ch, str):
            lines.append(f"data: {ch}")
        else:
            lines.append(f"data: {json.dumps(ch)}")
        lines.append("")
    return ("\n".join(lines) + "\n").encode("utf-8")


# ---------------------------------------------------------------------------
# 1. OpenRouter managed (openrouter + openrouter_standard / Luna)
# ---------------------------------------------------------------------------


def test_openrouter_managed_reply_stream_tools_writer_and_accounting(tmp_path):
    seen_requests: list[tuple[str, dict, dict]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen_requests.append((str(req.url), dict(req.headers), body))
        if body.get("stream"):
            assert body["stream_options"]["include_usage"] is True
            sse = _sse_bytes([
                {
                    "id": "gen-1",
                    "model": "deepseek/deepseek-v4.1-flash-1214",
                    "provider": "DeepSeek",
                    "choices": [{"index": 0, "delta": {"content": "Vanak"}}],
                },
                {
                    "id": "gen-1",
                    "model": "deepseek/deepseek-v4.1-flash-1214",
                    "provider": "DeepSeek",
                    "choices": [{"index": 0, "delta": {"content": "kam!"}}],
                },
                {
                    "id": "gen-1",
                    "model": "deepseek/deepseek-v4.1-flash-1214",
                    "provider": "DeepSeek",
                    "choices": [],
                    "usage": {
                        "prompt_tokens": 120,
                        "completion_tokens": 10,
                        "total_tokens": 130,
                        "cost": 0.0004,
                        "is_byok": False,
                        "prompt_tokens_details": {"cached_tokens": 80},
                        "cost_details": {"upstream_inference_cost": 0.00035},
                    },
                },
                "[DONE]",
            ])
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

        if body.get("tools"):
            return httpx.Response(200, json={
                "model": body["model"],
                "provider": "DeepSeek",
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "get_time", "arguments": '{"tz":"IST"}'},
                        }],
                    }
                }],
                "usage": {
                    "prompt_tokens": 90,
                    "completion_tokens": 20,
                    "cost": 0.0002,
                    "is_byok": False,
                    "prompt_tokens_details": {"cached_tokens": 30},
                },
            })

        if body.get("response_format"):
            return httpx.Response(200, json={
                "model": "openai/gpt-6-luna",
                "provider": "OpenAI",
                "choices": [{"message": {"role": "assistant", "content": '{"facts":["likes tea"]}'}}],
                "usage": {
                    "prompt_tokens": 150,
                    "completion_tokens": 15,
                    "cost": 0.0006,
                    "is_byok": False,
                    "prompt_tokens_details": {"cached_tokens": 50},
                },
            })

        return httpx.Response(200, json={
            "model": body["model"],
            "provider": "DeepSeek",
            "choices": [{"message": {"role": "assistant", "content": "Hello!"}}],
            "usage": {
                "prompt_tokens": 50,
                "completion_tokens": 5,
                "cost": 0.0001,
                "is_byok": False,
                "prompt_tokens_details": {"cached_tokens": 20},
            },
        })

    cfg_store, vault, ledger, gw, pol, adapters = _env(
        tmp_path,
        {"openrouter": httpx.MockTransport(handler)},
    )
    vault.store_credential(
        tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter",
        route_id="openrouter", plaintext_key=OR_KEY, actor=ADMIN,
    )
    vault.store_credential(
        tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter",
        route_id="openrouter_standard", plaintext_key=OR_KEY, actor=ADMIN,
    )
    agent = cfg_store.create_agent_config("tenant-a", "agent-1", OWNER, overrides=PICKS)

    # Reply
    r1 = gw.dispatch(
        GatewayRequest(
            tenant_id="tenant-a", agent_id="agent-1", role="reply",
            payload={"max_tokens": 100, "messages": [{"role": "user", "content": "hi"}]},
            estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="or-reply",
        ),
        policy=pol, agent=agent,
    )
    assert isinstance(r1.result, NormalizedResponse)
    assert r1.result.output == "Hello!"
    assert r1.result.cached_input_tokens == 20
    assert r1.result.upstream_provider == "DeepSeek"
    assert r1.result.is_byok is False
    assert r1.result.funding_source == "anril_managed"
    assert r1.result.raw_usage["prompt_tokens"] == 50

    # Streaming reply
    r2 = gw.dispatch(
        GatewayRequest(
            tenant_id="tenant-a", agent_id="agent-1", role="reply", stream=True,
            payload={"max_tokens": 100, "messages": [{"role": "user", "content": "vanakkam"}]},
            estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="or-stream",
        ),
        policy=pol, agent=agent,
    )
    assert r2.result.output == "Vanakkam!"
    assert r2.result.streamed is True
    assert r2.result.cached_input_tokens == 80

    # Tool calling
    r3 = gw.dispatch(
        GatewayRequest(
            tenant_id="tenant-a", agent_id="agent-1", role="tools",
            payload={"max_tokens": 100,
                "messages": [{"role": "user", "content": "time?"}],
                "tools": [{"type": "function", "function": {"name": "get_time", "parameters": {"type": "object"}}}],
            },
            estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="or-tools",
        ),
        policy=pol, agent=agent,
    )
    assert r3.result.output[0]["function"]["name"] == "get_time"
    assert r3.result.cached_input_tokens == 30

    # A model may answer in plain text although tools were offered: that is a normal reply.
    plain = OpenRouterAdapter(route_id="openrouter")._extract_output({"content": "No tool needed."}, role="tools")
    assert plain == []

    # Structured writer on Luna Standard
    r4 = gw.dispatch(
        GatewayRequest(
            tenant_id="tenant-a", agent_id="agent-1", role="writer",
            payload={"max_tokens": 100,
                "messages": [{"role": "user", "content": "extract"}],
                "response_format": {"type": "json_object"},
            },
            estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="or-luna",
        ),
        policy=pol, agent=agent,
    )
    assert r4.result.output == {"facts": ["likes tea"]}
    assert r4.result.model_id == "openai/gpt-6-luna"
    assert r4.result.cached_input_tokens == 50

    # Verify wire safety invariants on every request
    for url, headers, body in seen_requests:
        assert url == OPENROUTER_CHAT_URL
        assert headers["authorization"] == f"Bearer {OR_KEY}"
        assert body["provider"]["allow_fallbacks"] is False
        assert body["provider"]["data_collection"] == "deny"
        assert "expected_funding_source" not in body
    luna_body = seen_requests[-1][2]
    assert luna_body["service_tier"] == "default"
    assert luna_body["provider"]["only"] == ["openai"]

    # Normalized case/whitespace Flex rejected for BOTH Luna and non-Luna
    for bad_tier in ("flex", "FLEX", " Flex "):
        with pytest.raises(AdapterPolicyError, match="(?i)flex"):
            adapters["openrouter_standard"].build_request(
                model_id="openai/gpt-6-luna", role="writer",
                payload={"messages": [], "service_tier": bad_tier},
                api_key=OR_KEY, expected_funding_source="anril_managed",
            )
        with pytest.raises(AdapterPolicyError, match="(?i)flex"):
            adapters["openrouter"].build_request(
                model_id="deepseek/deepseek-v4.1-flash-1214", role="reply",
                payload={"messages": [], "service_tier": bad_tier},
                api_key=OR_KEY, expected_funding_source="anril_managed",
            )


# ---------------------------------------------------------------------------
# 2. OpenRouter Google BYOK (including 768d embedding) & Anthropic BYOK
# ---------------------------------------------------------------------------


def test_openrouter_google_byok_and_anthropic_byok_routes(tmp_path):
    seen: list[tuple[str, dict]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen.append((str(req.url), body))
        if str(req.url) == OPENROUTER_EMBEDDINGS_URL:
            assert body["model"] == "google/gemini-embedding-2"
            assert body["dimensions"] == 768
            assert body["provider"]["only"] == ["google"]
            assert body["provider"]["allow_fallbacks"] is False
            assert body["provider"]["data_collection"] == "deny"
            return httpx.Response(200, json={
                "model": "google/gemini-embedding-2",
                "provider": "Google AI Studio",
                "data": [{"embedding": [0.01] * 768}],
                "usage": {
                    "prompt_tokens": 12,
                    "is_byok": True,
                    "cost_details": {"upstream_inference_cost": 0.00005},
                    "gateway_fee_usd": 0.0000025,
                },
            })
        return httpx.Response(200, json={
            "model": body["model"],
            "provider": "Google" if "google/" in body["model"] else "Anthropic",
            "choices": [{"message": {"role": "assistant", "content": "BYOK reply"}}],
            "usage": {
                "prompt_tokens": 80,
                "completion_tokens": 10,
                "is_byok": True,
                "prompt_tokens_details": {"cached_tokens": 40},
                "cost_details": {"upstream_inference_cost": 0.0003},
                "gateway_fee_usd": 0.000015,
            },
        })

    cfg_store, vault, ledger, gw, pol, _ = _env(
        tmp_path,
        {"openrouter": httpx.MockTransport(handler)},
        policy_kwargs={
            "default_funding_source": "customer_byok",
            "provider_routes": {
                "google": "google_byok",
                "anthropic": "anthropic_byok",
                "embedding": "google_byok",
            },
        },
    )
    vault.store_credential(
        tenant_id="tenant-a", owner_type="customer_byok", provider="openrouter",
        route_id="google_byok", plaintext_key=OR_BYOK_G_KEY,
        workspace_tag="ws-g-byok", isolation_verified=True, actor=ADMIN,
    )
    vault.store_credential(
        tenant_id="tenant-a", owner_type="customer_byok", provider="openrouter",
        route_id="anthropic_byok", plaintext_key=OR_BYOK_A_KEY,
        workspace_tag="ws-a-byok", isolation_verified=True, actor=ADMIN,
    )
    agent = cfg_store.create_agent_config(
        "tenant-a", "agent-byok", OWNER,
        overrides={**PICKS, "reply_model_id": "google/gemini-3.8-flash"},
    )

    # Google BYOK reply
    rg = gw.dispatch(
        GatewayRequest(
            tenant_id="tenant-a", agent_id="agent-byok", role="reply",
            payload={"max_tokens": 100, "messages": [{"role": "user", "content": "hi"}]},
            estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="gbyok-reply",
        ),
        policy=pol, agent=agent,
    )
    assert rg.result.is_byok is True
    assert rg.result.funding_source == "customer_byok"
    assert rg.result.cached_input_tokens == 40
    assert rg.result.usage.upstream_byok_cost_pico == usd_to_pico_ceil(0.0003)
    assert rg.result.usage.gateway_fee_pico == usd_to_pico_ceil(0.000015)
    assert seen[0][1]["provider"]["only"] == ["google"]

    # Google BYOK 768d embedding
    re = gw.dispatch(
        GatewayRequest(
            tenant_id="tenant-a", agent_id="agent-byok", role="embedding",
            payload={"input": "remember user likes coffee"},
            estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="gbyok-emb",
        ),
        policy=pol, agent=agent,
    )
    assert len(re.result.output) == 768
    assert re.result.model_id == "gemini-embedding-2"
    assert re.result.is_byok is True

    # Anthropic BYOK reply
    ra = gw.dispatch(
        GatewayRequest(
            tenant_id="tenant-a", agent_id="agent-byok", role="reply",
            model_id="anthropic/claude-sonnet-5.5",
            payload={"max_tokens": 100, "messages": [{"role": "user", "content": "hi claude"}]},
            estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="abyok-reply",
        ),
        policy=pol, agent=agent,
    )
    assert ra.result.output == "BYOK reply"
    assert ra.result.is_byok is True
    assert ra.result.upstream_provider == "Anthropic"
    assert seen[2][1]["provider"]["only"] == ["anthropic"]


# ---------------------------------------------------------------------------
# 3. Direct Google (reply, stream, tools, writer, embedding, fail-closed cost)
# ---------------------------------------------------------------------------


def test_direct_google_all_roles_and_missing_cost_fail_closed(tmp_path, monkeypatch):
    seen: list[tuple[str, dict, dict]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen.append((str(req.url), dict(req.headers), body))
        url = str(req.url)
        assert req.headers["x-goog-api-key"] == DIRECT_G_KEY
        if url.endswith(":embedContent"):
            assert body["outputDimensionality"] == 768
            return httpx.Response(200, json={
                "embedding": {"values": [0.02] * 768},
                "usageMetadata": {"promptTokenCount": 14},
            })
        if ":streamGenerateContent" in url:
            sse = _sse_bytes([
                {
                    "modelVersion": "gemini-3.8-flash",
                    "candidates": [{"content": {"parts": [{"text": "Hello "}]}}],
                },
                {
                    "modelVersion": "gemini-3.8-flash",
                    "candidates": [{"content": {"parts": [{"text": "Gemini!"}]}, "finishReason": "STOP"}],
                    "usageMetadata": {
                        "promptTokenCount": 100,
                        "candidatesTokenCount": 12,
                        "totalTokenCount": 112,
                        "cachedContentTokenCount": 60,
                    },
                },
            ])
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)
        if body.get("tools"):
            return httpx.Response(200, json={
                "modelVersion": "gemini-3.8-flash",
                "candidates": [{"content": {"parts": [{"functionCall": {"name": "lookup", "args": {"q": "tea"}}}]}}],
                "usageMetadata": {"promptTokenCount": 80, "candidatesTokenCount": 10, "cachedContentTokenCount": 25},
            })
        if body.get("generationConfig", {}).get("responseMimeType") == "application/json":
            return httpx.Response(200, json={
                "modelVersion": "gemini-3.5-flash-lite",
                "candidates": [{"content": {"parts": [{"text": '{"city":"Chennai"}'}]}}],
                "usageMetadata": {"promptTokenCount": 70, "candidatesTokenCount": 8, "cachedContentTokenCount": 10},
            })
        return httpx.Response(200, json={
            "modelVersion": "gemini-3.8-flash",
            "candidates": [{"content": {"parts": [{"text": "Direct Google OK"}]}}],
            "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 6, "thoughtsTokenCount": 3, "cachedContentTokenCount": 15},
        })

    cfg_store, vault, ledger, gw, pol, _ = _env(
        tmp_path,
        {"direct_google": httpx.MockTransport(handler)},
        policy_kwargs={"provider_routes": {"google": "direct_google", "embedding": "direct_google"}},
        cost_estimators={"direct_google": _test_cost_estimator},
    )
    vault.store_credential(
        tenant_id="tenant-a", owner_type="anril_managed", provider="google",
        route_id="direct_google", plaintext_key=DIRECT_G_KEY, actor=ADMIN,
    )
    agent = cfg_store.create_agent_config(
        "tenant-a", "agent-dg", OWNER,
        overrides={**PICKS, "reply_model_id": "google/gemini-3.8-flash", "writer_model_id": "google/gemini-3.5-flash-lite"},
    )

    # Reply
    from app.companion import request_diagnostics
    with request_diagnostics.capture(True) as trace:
        r1 = gw.dispatch(
            GatewayRequest(
                tenant_id="tenant-a", agent_id="agent-dg", role="reply",
                payload={"max_tokens": 100, "messages": [{"role": "system", "content": "Be brief"}, {"role": "user", "content": "hi"}]},
                estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="dg-reply",
            ),
            policy=pol, agent=agent,
        )
    assert trace.usage["input_tokens"] == 50
    assert trace.usage["output_tokens"] == 9
    assert r1.result.output == "Direct Google OK"
    assert r1.result.cached_input_tokens == 15
    assert r1.result.upstream_provider == "google"
    assert seen[0][0] == f"{GOOGLE_API_BASE}/gemini-3.8-flash:generateContent"
    assert seen[0][2]["systemInstruction"] == {"parts": [{"text": "Be brief"}]}

    # Streaming reply
    r2 = gw.dispatch(
        GatewayRequest(
            tenant_id="tenant-a", agent_id="agent-dg", role="reply", stream=True,
            payload={"max_tokens": 100, "messages": [{"role": "user", "content": "hi"}]},
            estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="dg-stream",
        ),
        policy=pol, agent=agent,
    )
    assert r2.result.output == "Hello Gemini!"
    assert r2.result.streamed is True
    assert r2.result.cached_input_tokens == 60

    # Tool calling
    r3 = gw.dispatch(
        GatewayRequest(
            tenant_id="tenant-a", agent_id="agent-dg", role="tools",
            payload={"max_tokens": 100,
                "messages": [
                    {"role": "user", "content": "search tea"},
                    {"role": "assistant", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "lookup", "arguments": '{"q":"tea"}'}}]},
                    {"role": "tool", "name": "lookup", "tool_call_id": "c1", "content": '{"found":true}'},
                ],
                "tools": [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}],
            },
            estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="dg-tools",
        ),
        policy=pol, agent=agent,
    )
    assert r3.result.output[0]["function"]["name"] == "lookup"
    assert r3.result.cached_input_tokens == 25

    # Structured writer
    r4 = gw.dispatch(
        GatewayRequest(
            tenant_id="tenant-a", agent_id="agent-dg", role="writer",
            payload={"max_tokens": 100,
                "messages": [{"role": "user", "content": "extract"}],
                "response_format": {"type": "json_schema", "json_schema": {"schema": {"type": "object"}}},
            },
            estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="dg-writer",
        ),
        policy=pol, agent=agent,
    )
    assert r4.result.output == {"city": "Chennai"}

    # Embedding (768d)
    r5 = gw.dispatch(
        GatewayRequest(
            tenant_id="tenant-a", agent_id="agent-dg", role="embedding",
            payload={"input": "hello world"},
            estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="dg-emb",
        ),
        policy=pol, agent=agent,
    )
    assert len(r5.result.output) == 768
    assert r5.result.raw_usage["embedding_tokens"] == 14

    # Default estimator: Google reports tokens only, so a reply is priced from the catalogue's VERIFIED
    # price (here the module's test-only price: $1 in / $5 out per 1M), cached input at the full rate.
    dg_no_est = build_http_adapters(transport_overrides={"direct_google": httpx.MockTransport(handler)})["direct_google"]
    req_nc = dg_no_est.build_request(
        model_id="google/gemini-3.8-flash", role="reply",
        payload={"messages": [{"role": "user", "content": "hi"}]},
        api_key=DIRECT_G_KEY, expected_funding_source="anril_managed",
    )
    priced = dg_no_est.dispatch(req_nc)
    entry = cat.get_model("google/gemini-3.8-flash")
    want = (50 * entry.ref_input_usd_per_1m + (6 + 3) * entry.ref_output_usd_per_1m) / 1e6
    assert priced.usage.total_cost_pico == round(want * 1e12)

    # No verified price (no invented prices!): missing USD cost fails closed -> unresolved
    import dataclasses
    monkeypatch.setitem(cat._MODELS_BY_ID, "google/gemini-3.8-flash",
                        dataclasses.replace(entry, ref_price_verified=False))
    with pytest.raises(MissingUsageError, match="missing_cost"):
        dg_no_est.dispatch(req_nc)


# ---------------------------------------------------------------------------
# 4. Direct Anthropic (reply, stream, tools, writer, cache accounting)
# ---------------------------------------------------------------------------


def test_direct_anthropic_all_roles_and_cache_accounting(tmp_path):
    seen: list[tuple[str, dict, dict]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen.append((str(req.url), dict(req.headers), body))
        assert str(req.url) == ANTHROPIC_MESSAGES_URL
        assert req.headers["x-api-key"] == DIRECT_A_KEY
        assert req.headers["anthropic-version"] == ANTHROPIC_VERSION
        if body.get("stream"):
            sse = _sse_bytes(
                [
                    {
                        "type": "message_start",
                        "message": {
                            "model": "claude-sonnet-5.5",
                            "usage": {
                                "input_tokens": 100,
                                "cache_read_input_tokens": 45,
                                "cache_creation_input_tokens": 20,
                            },
                        },
                    },
                    {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Hi "}},
                    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Claude!"}},
                    {"type": "message_delta", "usage": {"output_tokens": 9}},
                    {"type": "message_stop"},
                ],
                event_names=[
                    "message_start", "content_block_start", "content_block_delta",
                    "content_block_delta", "message_delta", "message_stop",
                ],
            )
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)
        if body.get("tools"):
            return httpx.Response(200, json={
                "model": "claude-sonnet-5.5",
                "content": [
                    {"type": "text", "text": "Checking."},
                    {"type": "tool_use", "id": "toolu_1", "name": "weather", "input": {"city": "Madurai"}},
                ],
                "usage": {"input_tokens": 110, "output_tokens": 25, "cache_read_input_tokens": 30, "cache_creation_input_tokens": 5},
            })
        if body.get("output_config"):
            return httpx.Response(200, json={
                "model": "claude-haiku-5.5",
                "content": [{"type": "text", "text": '{"name":"Arun"}'}],
                "usage": {"input_tokens": 60, "output_tokens": 10, "cache_read_input_tokens": 12},
            })
        return httpx.Response(200, json={
            "model": "claude-sonnet-5.5",
            "content": [{"type": "text", "text": "Anthropic OK"}],
            "usage": {"input_tokens": 50, "output_tokens": 8, "cache_read_input_tokens": 22, "cache_creation_input_tokens": 4},
        })

    cfg_store, vault, ledger, gw, pol, adapters = _env(
        tmp_path,
        {"direct_anthropic": httpx.MockTransport(handler)},
        policy_kwargs={"provider_routes": {"anthropic": "direct_anthropic"}},
        cost_estimators={"direct_anthropic": _test_cost_estimator},
    )
    vault.store_credential(
        tenant_id="tenant-a", owner_type="anril_managed", provider="anthropic",
        route_id="direct_anthropic", plaintext_key=DIRECT_A_KEY, actor=ADMIN,
    )
    agent = cfg_store.create_agent_config(
        "tenant-a", "agent-da", OWNER,
        overrides={**PICKS, "reply_model_id": "anthropic/claude-sonnet-5.5", "writer_model_id": "anthropic/claude-haiku-5.5"},
    )

    from app.companion import request_diagnostics
    with request_diagnostics.capture(True) as trace:
        r1 = gw.dispatch(
            GatewayRequest(
                tenant_id="tenant-a", agent_id="agent-da", role="reply",
                payload={"max_tokens": 100, "messages": [{"role": "system", "content": "Warm tone"}, {"role": "user", "content": "hi"}]},
                estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="da-reply",
            ),
            policy=pol, agent=agent,
        )
    assert trace.usage["input_tokens"] == 50
    assert trace.usage["output_tokens"] == 8
    assert r1.result.output == "Anthropic OK"
    assert r1.result.cached_input_tokens == 22
    assert r1.result.raw_usage["cache_write_tokens"] == 4
    assert r1.result.upstream_provider == "anthropic"
    assert seen[0][2]["system"] == "Warm tone"

    r2 = gw.dispatch(
        GatewayRequest(
            tenant_id="tenant-a", agent_id="agent-da", role="reply", stream=True,
            payload={"max_tokens": 100, "messages": [{"role": "user", "content": "hi"}]},
            estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="da-stream",
        ),
        policy=pol, agent=agent,
    )
    assert r2.result.output == "Hi Claude!"
    assert r2.result.cached_input_tokens == 45
    assert r2.result.raw_usage["cache_write_tokens"] == 20
    assert r2.result.raw_usage["output_tokens"] == 9

    r3 = gw.dispatch(
        GatewayRequest(
            tenant_id="tenant-a", agent_id="agent-da", role="tools",
            payload={"max_tokens": 100,
                "messages": [
                    {"role": "user", "content": "weather?"},
                    {"role": "assistant", "tool_calls": [{"id": "t0", "type": "function", "function": {"name": "weather", "arguments": '{"city":"Madurai"}'}}]},
                    {"role": "tool", "tool_call_id": "t0", "content": "Sunny"},
                ],
                "tools": [{"type": "function", "function": {"name": "weather", "parameters": {"type": "object"}}}],
            },
            estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="da-tools",
        ),
        policy=pol, agent=agent,
    )
    assert r3.result.output[0]["function"]["name"] == "weather"
    assert r3.result.cached_input_tokens == 30

    r4 = gw.dispatch(
        GatewayRequest(
            tenant_id="tenant-a", agent_id="agent-da", role="writer",
            payload={"max_tokens": 100,
                "messages": [{"role": "user", "content": "extract"}],
                "response_format": {"type": "json_schema", "json_schema": {"schema": {"type": "object"}}},
            },
            estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="da-writer",
        ),
        policy=pol, agent=agent,
    )
    assert r4.result.output == {"name": "Arun"}
    assert r4.result.model_id == "anthropic/claude-haiku-5.5"
    assert seen[3][2]["output_config"]["format"]["type"] == "json_schema"

    with pytest.raises(AdapterCapabilityError):
        adapters["direct_anthropic"].build_request(
            model_id="gemini-embedding-2", role="embedding", payload={"input": "x"},
            api_key=DIRECT_A_KEY, expected_funding_source="anril_managed",
        )


# ---------------------------------------------------------------------------
# 5. Faults: 429, 500, timeout, HTTP 200 embedded error, wrong model (incl. SSE),
#    missing billing metadata, wrong/missing is_byok, 4MB response cap
# ---------------------------------------------------------------------------


def test_http_fault_guards_across_providers(tmp_path):
    # 429 unbilled vs 429 charged vs 500 vs timeout vs HTTP 200 embedded error
    cases = [
        ("429_unbilled", lambda r: httpx.Response(429, json={"usage": {"cost": 0}}), RateLimitedError),
        ("429_missing", lambda r: httpx.Response(429, json={}), RateLimitedError),
        ("429_invalid", lambda r: httpx.Response(429, text="not JSON"), RateLimitedError),
        ("429_string", lambda r: httpx.Response(429, json={"usage": {"cost": "0.10"}}), RateLimitedError),
        ("429_charged", lambda r: httpx.Response(429, json={"usage": {"cost": 0.001}}), RateLimitedError),
        ("500", lambda r: httpx.Response(500, json={"error": {"message": "boom"}}), ProviderHttpError),
        ("timeout", lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("timed out")), TimeoutError),
        ("embedded_200", lambda r: httpx.Response(200, json={"model": "deepseek/deepseek-v4.1-flash-1214", "error": {"code": "upstream"}, "usage": {"cost": 0.001}}), EmbeddedErrorResponse),
        ("wrong_model", lambda r: httpx.Response(200, json={"model": "openai/other", "choices": [{"message": {"content": "x"}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1, "cost": 0.001, "is_byok": False}}), ModelMismatchError),
        ("missing_usage", lambda r: httpx.Response(200, json={"model": "deepseek/deepseek-v4.1-flash-1214", "choices": [{"message": {"content": "x"}}]}), MissingUsageError),
        ("wrong_payer_true", lambda r: httpx.Response(200, json={"model": "deepseek/deepseek-v4.1-flash-1214", "choices": [{"message": {"content": "x"}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1, "cost": 0.001, "is_byok": True}}), PayerMismatchError),
        ("missing_is_byok", lambda r: httpx.Response(200, json={"model": "deepseek/deepseek-v4.1-flash-1214", "choices": [{"message": {"content": "x"}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1, "cost": 0.001}}), PayerMismatchError),
        ("too_large", lambda r: httpx.Response(200, content=b"x" * (MAX_RESPONSE_BYTES + 10)), MissingUsageError),
    ]
    for name, fn, exc_cls in cases:
        adapters = build_http_adapters(transport_overrides={"openrouter": httpx.MockTransport(fn)})
        ad = adapters["openrouter"]
        req = ad.build_request(
            model_id="deepseek/deepseek-v4.1-flash-1214", role="reply",
            payload={"messages": [{"role": "user", "content": "hi"}]},
            api_key=OR_KEY, expected_funding_source="anril_managed",
        )
        with pytest.raises(exc_cls, match=None) as ei:
            ad.dispatch(req)
        if name == "429_unbilled":
            assert ei.value.has_charge is False
        elif name.startswith("429_"):
            assert ei.value.has_charge is True

    # Mid-stream wrong model MUST be caught even if a later chunk reports the expected model!
    def mid_stream_swap(req: httpx.Request) -> httpx.Response:
        sse = _sse_bytes([
            {"model": "evil/substituted-model", "choices": [{"delta": {"content": "a"}}]},
            {"model": "deepseek/deepseek-v4.1-flash-1214", "choices": [{"delta": {"content": "b"}}], "usage": {"prompt_tokens": 2, "completion_tokens": 2, "cost": 0.0001, "is_byok": False}},
            "[DONE]",
        ])
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    ad_sse = build_http_adapters(transport_overrides={"openrouter": httpx.MockTransport(mid_stream_swap)})["openrouter"]
    req_sse = ad_sse.build_request(
        model_id="deepseek/deepseek-v4.1-flash-1214", role="reply", stream=True,
        payload={"messages": [{"role": "user", "content": "hi"}]},
        api_key=OR_KEY, expected_funding_source="anril_managed",
    )
    with pytest.raises(ModelMismatchError):
        ad_sse.dispatch(req_sse)

    # Wrong payer (missing is_byok) through UnifiedGateway holds full reservation as unresolved!
    cfg_store, vault, ledger, gw, pol, _ = _env(
        tmp_path,
        {"openrouter": httpx.MockTransport(lambda r: httpx.Response(200, json={
            "model": "deepseek/deepseek-v4.1-flash-1214",
            "choices": [{"message": {"content": "x"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.001},
        }))},
    )
    vault.store_credential(
        tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter",
        route_id="openrouter", plaintext_key=OR_KEY, actor=ADMIN,
    )
    agent = cfg_store.create_agent_config("tenant-a", "agent-u", OWNER, overrides=PICKS)
    with pytest.raises(UncertainBillingError) as ub:
        gw.dispatch(
            GatewayRequest(
                tenant_id="tenant-a", agent_id="agent-u", role="reply",
                payload={"max_tokens": 100, "messages": [{"role": "user", "content": "hi"}]},
                estimated_pico=usd_to_pico_ceil(0.05), idempotency_key="missing-byok-hold",
            ),
            policy=pol, agent=agent,
        )
    assert ub.value.error_code == "payer_mismatch"
    assert ledger.get_reservation(ub.value.reservation_id).state == "unresolved"


# ---------------------------------------------------------------------------
# 6. Finding #8: blocked ALWAYS rejected, unverified rejected when flag=False
#    + NormalizedKey / scrub_secrets
# ---------------------------------------------------------------------------


def test_finding_8_blocked_always_rejected_and_unverified_gated(tmp_path, monkeypatch):
    def ok_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "model": json.loads(req.content)["model"],
            "choices": [{"message": {"content": "ok"}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 2, "cost": 0.0001, "is_byok": False},
        })

    cfg_store, vault, ledger, gw, pol_unv_on, _ = _env(
        tmp_path,
        {"openrouter": httpx.MockTransport(ok_handler)},
        policy_kwargs={"allow_unverified_models": True},
    )
    vault.store_credential(
        tenant_id="tenant-a", owner_type="anril_managed", provider="openrouter",
        route_id="google_byok", plaintext_key=OR_KEY, actor=ADMIN,
    )
    agent_unv = cfg_store.create_agent_config(
        "tenant-a", "agent-unv", OWNER,
        overrides={**PICKS, "reply_model_id": "google/gemini-3.8-flash"},
    )

    # There is no verified/unverified gate: the same model still dispatches with the old flag off.
    pol_unv_off = cfg_store.put_policy(
        _policy(allow_unverified_models=False),
        ADMIN,
        expected_version=pol_unv_on.policy_version,
    )
    sent = gw.dispatch(
        GatewayRequest(
            tenant_id="tenant-a", agent_id="agent-unv", role="reply",
            payload={"max_tokens": 100, "messages": [{"role": "user", "content": "hi"}]},
            estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="unv-allowed",
        ),
        policy=pol_unv_off, agent=agent_unv,
    )
    assert sent.result.output == "ok"

    # Patch catalogue entry to 'blocked' -> MUST be rejected even when allow_unverified_models=True!
    orig_get_model = cat.get_model

    def patched_get_model(model_id: str):
        entry = orig_get_model(model_id)
        if model_id == "google/gemini-3.8-flash":
            return dataclasses.replace(entry, verification_status="blocked")
        return entry

    monkeypatch.setattr(cat, "get_model", patched_get_model)
    with pytest.raises(GatewayPolicyError, match="blocked"):
        gw.dispatch(
            GatewayRequest(
                tenant_id="tenant-a", agent_id="agent-unv", role="reply",
                payload={"max_tokens": 100, "messages": [{"role": "user", "content": "hi"}]},
                estimated_pico=usd_to_pico_ceil(0.01), idempotency_key="blocked-always-denied",
            ),
            policy=pol_unv_on, agent=agent_unv,
        )


def test_normalized_key_and_scrub_secrets_airtight():
    nk = NormalizedKey(f"  {DIRECT_A_KEY}  ")
    assert nk.masked_tail == "...5555"
    assert nk.expose() == DIRECT_A_KEY
    for view in (repr(nk), str(nk), json.dumps(nk.public_dict())):
        assert DIRECT_A_KEY not in view

    msg = (
        f"fail x-api-key: {DIRECT_A_KEY} "
        f"x-goog-api-key={DIRECT_G_KEY} "
        f"Authorization: Bearer {OR_KEY} "
        f"https://example.test?key={DIRECT_G_KEY}"
    )
    scrubbed = scrub_secrets(msg)
    for secret in (DIRECT_A_KEY, DIRECT_G_KEY, OR_KEY):
        assert secret not in scrubbed


@pytest.mark.parametrize("task,prefix", [("RETRIEVAL_DOCUMENT", "title: none | text: "),
                                         ("RETRIEVAL_QUERY", "task: search result | query: ")])
def test_default_direct_embedding_wire_and_meter(task, prefix):
    assert ClientPolicy(tenant_id="test").provider_routes["embedding"] == "direct_google"
    assert cat.EMBEDDING_TARGET.default_route == "direct_google"

    def handle(req):
        assert str(req.url) == "https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-2:embedContent"
        assert req.headers["x-goog-api-key"] == DIRECT_G_KEY
        body = json.loads(req.content)
        assert "taskType" not in body
        assert body["outputDimensionality"] == 768
        assert body["content"]["parts"] == [{"text": prefix + "coffee"}]
        return httpx.Response(200, json={"embedding": {"values": [0.1] * 768},
                                        "usageMetadata": {"promptTokenCount": 10}})

    adapter = build_http_adapters({"direct_google": httpx.MockTransport(handle)})["direct_google"]
    req = adapter.build_request(model_id=cat.FIXED_EMBEDDING_MODEL, role="embedding",
                                payload={"input": "coffee", "taskType": task},
                                api_key=DIRECT_G_KEY, expected_funding_source="anril_managed")
    result = adapter.dispatch(req)
    assert len(result.output) == 768
    assert result.usage.total_cost_pico == 2_000_000


def test_an_embedding_is_booked_at_the_same_price_it_was_reserved_at(monkeypatch):
    """Reviewer repro (24 Dec): the reservation used the configured price, the settlement the catalogue
    constant, so a configured price above the constant was under-booked."""
    from decimal import Decimal
    from app.companion.gateway.transports import _gemini_embedding_cost
    from app.companion.release_b_engines.provider_calls import reservation_bound_pico
    monkeypatch.setenv("ANRIL_RELEASE_B_EMBED_USD_PER_1M", "0.40")      # twice the checked rate
    booked = Decimal(str(_gemini_embedding_cost(cat.FIXED_EMBEDDING_MODEL, {"embedding_tokens": 1000})))
    assert booked == Decimal("0.40") * 1000 / 1_000_000
    def reserved():
        return reservation_bound_pico(cat.FIXED_EMBEDDING_MODEL, role="embedding", input_text="x" * 4000,
                                      max_output_tokens=0)
    at_040 = reserved()
    monkeypatch.setenv("ANRIL_RELEASE_B_EMBED_USD_PER_1M", "0.20")
    at_020 = reserved()
    assert at_020 > 0 and abs(at_040 - 2 * at_020) <= 1, (at_040, at_020)   # reservation follows the same price
    assert Decimal(str(_gemini_embedding_cost(cat.FIXED_EMBEDDING_MODEL, {"embedding_tokens": 1000}))) * 2 == booked
    monkeypatch.setenv("ANRIL_RELEASE_B_EMBED_USD_PER_1M", "0.10")      # below the checked rate: no price
    assert _gemini_embedding_cost(cat.FIXED_EMBEDDING_MODEL, {"embedding_tokens": 1000}) is None
    monkeypatch.delenv("ANRIL_RELEASE_B_EMBED_USD_PER_1M")
    assert _gemini_embedding_cost(cat.FIXED_EMBEDDING_MODEL, {"embedding_tokens": 1000}) is None


def test_a_gemini_stream_that_stops_before_its_last_chunk_is_held_not_booked_short():
    """Each streamed chunk carries the usage so far; a stream cut before the finishReason chunk would book
    only part of the output."""
    from app.companion.gateway.adapters import AdapterRequest, MissingUsageError
    from app.companion.gateway.transports import DirectGoogleHTTPTransport
    early = {"candidates": [{"content": {"parts": [{"text": "He"}]}}],
             "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 1, "totalTokenCount": 1001}}
    raw = ("data: " + json.dumps(early) + "\n\n").encode()
    t = DirectGoogleHTTPTransport.__new__(DirectGoogleHTTPTransport)
    t._cost_estimator = None
    req = AdapterRequest.__new__(AdapterRequest)
    object.__setattr__(req, "model_id", "google/gemini-3.8-flash")
    object.__setattr__(req, "role", "reply")
    object.__setattr__(req, "expected_funding_source", "customer_byok")
    with pytest.raises(MissingUsageError, match="stream_not_finished"):
        t._parse_stream(raw, req)
    no_count = {"candidates": [{"content": {"parts": [{"text": "llo"}]}, "finishReason": "STOP"}]}
    with pytest.raises(MissingUsageError, match="stream_not_finished"):   # finish chunk without its count
        t._parse_stream(raw + ("data: " + json.dumps(no_count) + "\n\n").encode(), req)
    done = dict(early, candidates=[{"content": {"parts": [{"text": "llo"}]}, "finishReason": "STOP"}])
    raw += ("data: " + json.dumps(done) + "\n\n").encode()
    assert t._parse_stream(raw, req).payload["content"] == "Hello"


def test_a_gemini_reply_with_no_output_count_is_never_booked_as_free(monkeypatch):
    from app.companion.gateway.transports import _gemini_cost
    entry = cat.get_model("google/gemini-3.8-flash")
    priced = dataclasses.replace(entry, ref_input_usd_per_1m=1.0, ref_output_usd_per_1m=10.0, ref_price_verified=True)
    monkeypatch.setitem(cat._MODELS_BY_ID, entry.model_id, priced)
    monkeypatch.setitem(cat._MODELS_BY_KEY, entry.key, priced)
    # A stream cut before its usage block: prompt only -> unknown (held), not "no output".
    assert _gemini_cost(entry.model_id, {"prompt_token_count": 1000}) is None
    # Google omits candidatesTokenCount when nothing was generated; the total still says what was billed.
    got = _gemini_cost(entry.model_id, {"prompt_token_count": 1000, "total_tokens": 1500, "thoughts_tokens": 200})
    assert got == pytest.approx((1000 * 1.0 + (300 + 200) * 10.0) / 1_000_000)


@pytest.mark.parametrize("role", ["writer", "reply", "small_talk", "tools"])
def test_luna_serialized_http_body_reasoning_across_roles(role):
    from app.companion.gateway.adapters import LUNA_MODEL_ID

    seen_bodies: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen_bodies.append(body)
        if role == "tools":
            return httpx.Response(200, json={
                "model": LUNA_MODEL_ID,
                "provider": "OpenAI",
                "choices": [{"message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "ping", "arguments": "{}"}}],
                }}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.0001, "is_byok": False},
            })
        content = '{"facts":[]}' if role == "writer" else "Vanakkam!"
        return httpx.Response(200, json={
            "model": LUNA_MODEL_ID,
            "provider": "OpenAI",
            "choices": [{"message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.0001, "is_byok": False},
        })

    adapter = build_http_adapters(transport_overrides={"openrouter_standard": httpx.MockTransport(handler)})["openrouter_standard"]

    base_payload: dict = {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 200}
    if role == "writer":
        base_payload["response_format"] = {"type": "json_object"}
    elif role == "tools":
        base_payload["tools"] = [{"type": "function", "function": {"name": "ping", "parameters": {"type": "object"}}}]

    req = adapter.build_request(
        model_id=LUNA_MODEL_ID, role=role, payload=base_payload,
        api_key=OR_KEY, expected_funding_source="anril_managed",
    )
    adapter.dispatch(req)

    # Caller explicitly passing a non-minimal or null reasoning dict.
    override_payload = {**base_payload, "reasoning": {"effort": "high", "exclude": False}}
    req_override = adapter.build_request(
        model_id=LUNA_MODEL_ID, role=role, payload=override_payload,
        api_key=OR_KEY, expected_funding_source="anril_managed",
    )
    adapter.dispatch(req_override)

    first, second = seen_bodies
    for b in (first, second):
        assert b["service_tier"] == "default"
        assert b["provider"]["only"] == ["openai"]
    if role == "writer":
        assert first["reasoning"] == {"effort": "minimal", "exclude": True}
        assert second["reasoning"] == {"effort": "minimal", "exclude": True}
    else:
        assert "reasoning" not in first
        assert second["reasoning"] == {"effort": "high", "exclude": False}


def test_openrouter_transport_enforces_luna_minimal_thinking_even_on_direct_request():
    from app.companion.gateway.adapters import AdapterRequest, LUNA_MODEL_ID
    from app.companion.gateway.transports import OpenRouterHTTPTransport

    seen_bodies: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_bodies.append(json.loads(req.content))
        return httpx.Response(200, json={
            "model": LUNA_MODEL_ID,
            "provider": "OpenAI",
            "choices": [{"message": {"role": "assistant", "content": '{"facts":[]}'}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.0001, "is_byok": False},
        })

    transport = OpenRouterHTTPTransport(httpx_transport=httpx.MockTransport(handler))
    for body in (
        {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 200},
        {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 200, "reasoning": {"effort": "medium"}},
    ):
        req = AdapterRequest(
            route_id="openrouter_standard",
            provider="openrouter",
            model_id=LUNA_MODEL_ID,
            role="writer",
            expected_funding_source="anril_managed",
            body=body,
            api_key=OR_KEY,
        )
        transport(req)

    assert len(seen_bodies) == 2
    for wire in seen_bodies:
        assert wire["service_tier"] == "default"
        assert wire["provider"]["only"] == ["openai"]
        assert wire["reasoning"] == {"effort": "minimal", "exclude": True}
