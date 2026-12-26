"""A provider that stops at the output limit says so (OpenAI/OpenRouter "length", Google "MAX_TOKENS", Anthropic
"max_tokens"). Every transport passes that on as finish_reason "length", the adapter keeps it, and a writer reply
is marked truncated, so a cut-off answer that still parses is never used as if it were whole (24 Dec)."""
from __future__ import annotations

import json

import httpx
import pytest

from app.companion.gateway.adapters import AdapterRequest
from app.companion.gateway.transports import (DirectAnthropicHTTPTransport, DirectGoogleHTTPTransport,
                                              OpenRouterHTTPTransport)

MSGS = {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 50}


def _req(route, provider, model, *, stream, funding="anril_managed"):
    return AdapterRequest(route_id=route, provider=provider, model_id=model, role="reply",
                          expected_funding_source=funding, body=dict(MSGS), api_key="test-key-offline",
                          stream=stream)


def _sse(chunks):
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content="".join(f"data: {json.dumps(c)}\n\n" for c in chunks).encode())


def _or(reason, stream):
    model = "google/gemini-3.1-flash-lite"
    usage = {"prompt_tokens": 5, "completion_tokens": 50, "cost": 0.0001, "is_byok": False}
    if stream:
        resp = _sse([{"model": model, "choices": [{"delta": {"content": "Hel"}}]},
                     {"model": model, "choices": [{"delta": {"content": "lo"}, "finish_reason": reason}]},
                     {"model": model, "choices": [], "usage": usage}])
    else:
        resp = httpx.Response(200, json={"model": model, "usage": usage, "choices": [
            {"message": {"role": "assistant", "content": "Hello"}, "finish_reason": reason}]})
    t = OpenRouterHTTPTransport(httpx_transport=httpx.MockTransport(lambda r: resp))
    return t(_req("openrouter", "openrouter", model, stream=stream)).payload


def _google(reason, stream):
    model = "google/gemini-3.1-flash-lite"
    meta = {"promptTokenCount": 5, "candidatesTokenCount": 50, "totalTokenCount": 55}
    last = {"candidates": [{"content": {"parts": [{"text": "lo"}]}, "finishReason": reason}], "usageMetadata": meta}
    if stream:
        resp = _sse([{"candidates": [{"content": {"parts": [{"text": "Hel"}]}}], "usageMetadata": meta}, last])
    else:
        resp = httpx.Response(200, json=dict(last, candidates=[dict(last["candidates"][0],
                                                                    content={"parts": [{"text": "Hello"}]})]))
    t = DirectGoogleHTTPTransport(httpx_transport=httpx.MockTransport(lambda r: resp),
                                  cost_estimator=lambda m, u: 0.0001)
    return t(_req("direct_google", "google", model, stream=stream, funding="customer_byok")).payload


def _anthropic(reason, stream):
    model = "anthropic/claude-haiku-5-5"
    if stream:
        resp = _sse([{"type": "message_start", "message": {"model": "claude-haiku-5-5",
                                                           "usage": {"input_tokens": 5, "output_tokens": 1}}},
                     {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                     {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Hello"}},
                     {"type": "message_delta", "delta": {"stop_reason": reason}, "usage": {"output_tokens": 50}},
                     {"type": "message_stop"}])
    else:
        resp = httpx.Response(200, json={"model": "claude-haiku-5-5", "type": "message", "stop_reason": reason,
                                         "content": [{"type": "text", "text": "Hello"}],
                                         "usage": {"input_tokens": 5, "output_tokens": 50}})
    t = DirectAnthropicHTTPTransport(httpx_transport=httpx.MockTransport(lambda r: resp),
                                     cost_estimator=lambda m, u: 0.0001)
    return t(_req("direct_anthropic", "anthropic", model, stream=stream, funding="customer_byok")).payload


CASES = [(_or, "length", "stop"), (_google, "MAX_TOKENS", "STOP"), (_anthropic, "max_tokens", "end_turn")]


@pytest.mark.parametrize("stream", [False, True], ids=["json", "stream"])
@pytest.mark.parametrize("call,cut,done", CASES, ids=["openrouter", "google", "anthropic"])
def test_every_transport_passes_the_cut_off_signal_on(call, cut, done, stream):
    cut_off = call(cut, stream)
    assert cut_off["content"] == "Hello" and cut_off["finish_reason"] == "length"
    assert call(done, stream)["finish_reason"] == "stop"
