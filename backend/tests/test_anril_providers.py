"""Provider contracts exercised exclusively with offline httpx transports."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from app.companion.memory_v3.live_providers import (
    BillingUnknown,
    BudgetExceeded,
    LiveProviders,
    ProviderError,
)

MSG = [{"role": "user", "content": "வணக்கம்"}]


def make(path, callback, tenant="kelir", cap=5):
    return LiveProviders(
        path / "cost.sqlite",
        tenant,
        cap,
        "router-test",
        "google-test",
        transport=httpx.MockTransport(callback),
    )


def answer(req, **updates):
    data = json.loads(req.content)
    reply = data["model"].startswith("deepseek/")
    result = {
        "model": data["model"],
        "provider": "Wafer" if reply else "OpenAI",
        "usage": {
            "prompt_tokens": 12,
            "completion_tokens": 2,
            "cost": 0.00001,
            "is_byok": False,
        },
        "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
    }
    return httpx.Response(200, json={**result, **updates})


def test_chat_pins_and_billing(tmp_path):
    bodies = []

    def route(req):
        assert req.headers["authorization"] == "Bearer router-test"
        assert str(req.url) == "https://openrouter.ai/api/v1/chat/completions"
        bodies.append(json.loads(req.content))
        return answer(req)

    p = make(tmp_path, route)
    assert p.write(MSG) == p.reply(MSG) == "ok"
    writer, reply = bodies
    assert writer["model"] == "openai/gpt-6-luna"
    assert writer["service_tier"] == "flex"
    assert writer["provider"]["only"] == ["openai/flex"]
    assert reply["model"] == "deepseek/deepseek-v4.1-flash-1214"
    assert reply["provider"]["only"] == ["wafer/us"]
    for body in bodies:
        assert body["provider"]["allow_fallbacks"] is False
        assert body["messages"] == MSG
    assert make(tmp_path, route).spent_inr() == 0.002


@pytest.mark.parametrize(
    "kind,prefix",
    [("query", "task: search result | query: "), ("document", "title: none | text: ")],
)
def test_embedding_contract(tmp_path, kind, prefix):
    def route(req):
        assert req.headers["x-goog-api-key"] == "google-test"
        assert "authorization" not in req.headers
        assert req.url.path.endswith("/gemini-embedding-2:batchEmbedContents")
        (item,) = json.loads(req.content)["requests"]
        assert item["outputDimensionality"] == 768
        assert item["content"]["parts"] == [{"text": prefix + "hi"}]
        return httpx.Response(
            200,
            json={
                "embeddings": [{"values": [0.1] * 768}],
                "usageMetadata": {"promptTokenCount": 4},
            },
        )

    p = make(tmp_path, route)
    assert p.embed("hi", kind) == [0.1] * 768
    assert p.spent_inr() == 0.00008


@pytest.mark.parametrize(
    "failure",
    [
        "timeout",
        "zero",
        "negative",
        "missing",
        "bad_provider",
        "wrong_model",
        "gemini",
        "overrun",
        "http",
        "malformed",
    ],
)
def test_unknown_is_reserved_without_retry_and_blocks_tenant(tmp_path, failure):
    calls = []

    def route(req):
        calls.append(req)
        if failure == "timeout":
            raise httpx.TimeoutException("secret")
        if failure == "bad_provider":
            return answer(req, provider="other")
        if failure == "wrong_model":
            return answer(req, model="other")
        if failure == "gemini":
            return httpx.Response(
                200,
                json={
                    "embeddings": [{"values": [0.1]}],
                    "usageMetadata": {"promptTokenCount": 1},
                },
            )
        if failure == "http":
            return httpx.Response(503)
        cost = {
            "zero": 0,
            "negative": -1,
            "missing": None,
            "overrun": 1,
            "malformed": "x",
        }[failure]
        return answer(
            req,
            usage={
                "prompt_tokens": 2,
                "completion_tokens": 1,
                "is_byok": False,
                "cost": cost,
            },
        )

    p = make(tmp_path, route)
    with pytest.raises(BillingUnknown) as exc:
        p.embed("hi", "query") if failure == "gemini" else p.write(MSG)
    assert "secret" not in str(exc.value)
    assert p.spent_inr() > 0
    with pytest.raises(BillingUnknown):
        make(tmp_path, route).reply(MSG)
    assert len(calls) == 1
    assert make(tmp_path, answer, tenant="other").write(MSG) == "ok"


def test_concurrent_reservation_and_cap(tmp_path):
    started, finish = threading.Event(), threading.Event()

    def route(req):
        started.set()
        assert finish.wait(5)
        return answer(req)

    p = make(tmp_path, route, cap=0.06)
    with ThreadPoolExecutor(max_workers=1) as pool:
        job = pool.submit(p.reply, MSG)
        assert started.wait(2)
        try:
            with pytest.raises(BudgetExceeded):
                make(tmp_path, answer, cap=0.06).reply(MSG)
        finally:
            finish.set()
        assert job.result() == "ok"
    assert p.spent_inr() == 0.001


def test_byok(tmp_path):
    def route(req):
        return answer(
            req,
            usage={
                "prompt_tokens": 5,
                "completion_tokens": 1,
                "is_byok": True,
                "cost": 0,
                "cost_details": {"upstream_inference_cost": 0.00001},
            },
        )

    p = make(tmp_path, route)
    assert p.write(MSG) == "ok"
    assert p.spent_inr() == 0.001


def test_reject_without_sending(tmp_path):
    p = make(tmp_path, lambda r: pytest.fail("unexpected request"), cap=0.00001)
    with pytest.raises(BudgetExceeded):
        p.reply(MSG)
    with pytest.raises((ValueError, ProviderError)):
        p.embed("x", "invalid")
    assert p.spent_inr() == 0


def test_stale_pending_blocks_even_after_day_rollover(tmp_path):
    import sqlite3
    from contextlib import closing

    p = make(tmp_path, lambda r: pytest.fail("unexpected request"))
    with closing(sqlite3.connect(tmp_path / "cost.sqlite")) as db, db:
        db.execute("""INSERT INTO provider_calls
            (tenant,day,model,reserved,units,state,created_at)
            VALUES ('kelir','2000-01-01','writer',100,100,'pending','2000-01-01')""")
    with pytest.raises(BillingUnknown):
        p.write(MSG)
    assert p.spent_inr() == 0


def test_truncation_settles_known_charge_without_returning_partial_text(tmp_path):
    def route(request):
        return answer(
            request,
            choices=[{"message": {"content": "partial"}, "finish_reason": "length"}],
        )

    p = make(tmp_path, route)
    with pytest.raises(ProviderError, match="usable response"):
        p.reply(MSG)
    assert p.spent_inr() == 0.001
    assert make(tmp_path, answer).reply(MSG) == "ok"


@pytest.mark.parametrize("invalid", [True, None, float("nan"), float("inf"), -1, 0])
def test_invalid_daily_caps_are_rejected(tmp_path, invalid):
    with pytest.raises(ValueError):
        make(tmp_path, answer, cap=invalid)


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_chart",
            "description": "Chart",
            "parameters": {"type": "object", "properties": {}},
        },
    }
]
CALL = {
    "type": "function",
    "id": "call_1",
    "function": {"name": "get_chart", "arguments": "{}"},
}


def tool_response(req, calls):
    return answer(
        req,
        choices=[
            {
                "finish_reason": "tool_calls",
                "message": {"content": None, "tool_calls": calls},
            }
        ],
    )


def test_round_trip(tmp_path):
    from app.companion import tools
    from app.companion.models import AppTool, ToolResult

    bodies = []

    def send(req):
        bodies.append(json.loads(req.content))
        return tool_response(req, [CALL]) if len(bodies) == 1 else answer(req)

    p = make(tmp_path, send)
    specs = tools.to_llm_tools([AppTool(name="get_chart", description="Chart")])
    text, calls = p.reply_with_tools(MSG, specs)
    assert (text, calls) == ("", [CALL])
    assert bodies[0]["tools"] == TOOLS
    more, _ = tools.round_messages(
        "openrouter",
        text,
        tools.normalize_calls(calls),
        [ToolResult(id="call_1", output="data")],
        {"get_chart"},
    )
    assert p.reply(MSG + more) == "ok"
    assert bodies[1]["messages"] == MSG + more
    assert p.spent_inr() == 0.002
    assert p.reply_with_tools(MSG, specs) == ("ok", [])


@pytest.mark.parametrize(
    "calls",
    [
        [CALL, CALL],
        [],
        [dict(CALL, id="")],
        [dict(CALL, function={"name": "other", "arguments": "{}"})],
        [dict(CALL, function={"name": "get_chart", "arguments": "[]"})],
        [dict(CALL, function={"name": "get_chart", "arguments": "invalid"})],
    ],
)
def test_bad_tool_output_is_charged_without_dispatch(tmp_path, calls):
    p = make(tmp_path, lambda req: tool_response(req, calls))
    with pytest.raises(ProviderError):
        p.reply_with_tools(MSG, TOOLS)
    assert p.spent_inr() == 0.001


def test_tool_validation_and_budget(tmp_path):
    p = make(tmp_path, lambda r: pytest.fail("unexpected request"), cap=0.044)
    with pytest.raises(ValueError):
        p.reply_with_tools(MSG, TOOLS * 2)
    with pytest.raises(ValueError):
        p.reply(MSG + [{"role": "tool", "tool_call_id": "unknown", "content": "no"}])
    with pytest.raises(ValueError):
        p.reply(MSG + [{"role": "assistant", "content": None, "tool_calls": [CALL]}])
    with pytest.raises(BudgetExceeded):
        p.reply_with_tools(
            MSG,
            [
                dict(
                    TOOLS[0], function=dict(TOOLS[0]["function"], description="a" * 500)
                )
            ],
        )
    assert p.spent_inr() == 0
