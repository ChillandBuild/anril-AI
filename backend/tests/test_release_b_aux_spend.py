"""Option C: a Release B turn's knowledge rewrite, judge, chip and embedding calls are booked in the ledger.

Only Google's answer is faked (below the hook): the real reserve, book and fallback code runs."""

from __future__ import annotations

import asyncio
from decimal import Decimal

import httpx
import pytest

from app.companion import memory_embed, release_b_aux_spend as aux
from app.companion.gateway.ledger import SpendingLedger, usd_to_pico_ceil
from app.services import ai_reply, token_meter

LITE = "gemini-3.5-flash-lite"            # $0.30 in / $2.50 out per 1M (Google, checked 24 Dec 2026)
MSG = [{"role": "user", "content": "Enna rasi enakku?"}]


@pytest.fixture
def led(tmp_path, monkeypatch):
    ledger = SpendingLedger(tmp_path / "ledger.db")
    ledger.configure_budget("t", daily_limit_pico=10**12)
    monkeypatch.setenv("ANRIL_RELEASE_B_EMBED_USD_PER_1M", "0.20")
    monkeypatch.setattr(ai_reply, "_provider_for", lambda tenant, model: ("gemini", LITE))
    monkeypatch.setattr(token_meter, "get_supabase", lambda: (_ for _ in ()).throw(RuntimeError("offline")),
                        raising=False)
    monkeypatch.setattr(memory_embed, "require_tenant_setting", lambda *a: "test-key")
    return ledger


def _google(monkeypatch, *answers):
    """Each answer: (input, output) token counts, or an exception to raise."""
    seen = []

    async def fake(*, model, messages, temperature, max_tokens, tenant_id, purpose):
        seen.append(model)
        a = answers[len(seen) - 1]
        if isinstance(a, BaseException):
            raise a
        token_meter.record_tokens(tenant_id, purpose, "gemini", model, *a)
        return "ok"
    monkeypatch.setattr(ai_reply, "gemini_chat_completion", fake)
    return seen


def _rows(ledger):
    with ledger._tx() as c:
        return [dict(r) for r in c.execute("SELECT * FROM gateway_reservations ORDER BY created_at").fetchall()]


def _run(ledger, coro_factory, tenant="t"):
    async def go():
        with aux.turn(ledger, tenant, "jothidar"):
            try:
                return await coro_factory(), aux.refused()
            except Exception as exc:
                return exc, aux.refused()
    return asyncio.run(go())


def _status(code):
    return httpx.HTTPStatusError("x", request=httpx.Request("POST", "https://g"), response=httpx.Response(code))


def test_a_rewrite_is_reserved_then_booked_at_googles_count_and_price(led, monkeypatch):
    _google(monkeypatch, (410, 96))
    out, refused = _run(led, lambda: ai_reply._llm_chat(MSG, max_tokens=300, tenant_id="t",
                                                         purpose="companion_kb_rewrite"))
    assert out == "ok" and refused == ()
    [row] = _rows(led)
    assert row["state"] == "settled" and row["operation_kind"] == "auxiliary"
    assert row["model_id"] == "google/" + LITE and row["role"] == "reply"
    assert row["actual_pico"] == usd_to_pico_ceil((Decimal("0.30") * 410 + Decimal("2.50") * 96) / 10**6)
    assert row["estimated_pico"] >= row["actual_pico"]


def test_no_token_counts_hold_the_charge_never_book_it_as_free(led, monkeypatch):
    _google(monkeypatch, (None, None))
    _run(led, lambda: ai_reply._llm_chat(MSG, max_tokens=300, tenant_id="t", purpose="companion_kb_judge"))
    [row] = _rows(led)
    assert row["state"] == "unresolved" and row["error_code"] == "aux_missing_usage"


def test_an_unbilled_429_is_released_and_the_fallback_model_is_booked(led, monkeypatch):
    seen = _google(monkeypatch, _status(429), (100, 10))
    out, _ = _run(led, lambda: ai_reply._llm_chat(MSG, max_tokens=300, tenant_id="t"))
    assert out == "ok" and seen[0] == LITE and seen[1] != LITE
    states = [r["state"] for r in _rows(led)]
    assert states[1] == "settled" and states[0] != "unresolved", states


def test_a_google_5xx_is_held_like_a_reply_and_stops_the_retry(led, monkeypatch):
    """Same rule as the Release B gateway: an error after sending may have been billed."""
    _google(monkeypatch, _status(503), (100, 10))
    out, refused = _run(led, lambda: ai_reply._llm_chat(MSG, max_tokens=300, tenant_id="t"))
    assert isinstance(out, aux.AuxSpendRefused) and refused         # the held charge refuses the retry
    assert [r["state"] for r in _rows(led)] == ["unresolved"]


def test_a_call_our_code_cancels_books_the_whole_reservation(led, monkeypatch):
    async def slow(**kw):
        await asyncio.sleep(10)
    monkeypatch.setattr(ai_reply, "gemini_chat_completion", slow)

    async def cancelled():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(ai_reply._llm_chat(MSG, max_tokens=300, tenant_id="t"), 0.05)
    _run(led, cancelled)
    [row] = _rows(led)
    assert row["state"] == "settled" and row["actual_pico"] == row["estimated_pico"]


def test_a_stopped_client_is_refused_before_anything_is_sent(led, monkeypatch):
    seen = _google(monkeypatch, (1, 1))
    r = led.reserve(idempotency_key="h", tenant_id="t", agent_id="jothidar", request_id="x", role="reply",
                    provider="google", route_id="direct_google", model_id="google/" + LITE,
                    funding_source="customer_byok", estimated_pico=1)
    led.mark_unresolved(r.reservation_id)
    out, refused = _run(led, lambda: ai_reply._llm_chat(MSG, max_tokens=300, tenant_id="t"))
    assert isinstance(out, aux.AuxSpendRefused) and refused and seen == []


def test_an_unpriced_model_is_refused_before_anything_is_sent(led, monkeypatch):
    seen = _google(monkeypatch, (1, 1))
    monkeypatch.setattr(ai_reply, "_provider_for", lambda tenant, model: ("gemini", "gemini-9-unknown"))
    out, refused = _run(led, lambda: ai_reply._llm_chat(MSG, max_tokens=300, tenant_id="t"))
    assert isinstance(out, aux.AuxSpendRefused) and seen == [] and _rows(led) == []
    assert any("gemini-9-unknown" in r for r in refused)


def _embed_http(monkeypatch, *answers):
    """Google's embedding endpoint: each answer is (status, usage count or None)."""
    sent = []

    def handler(request):
        status, count = answers[len(sent)]
        sent.append(status)
        body = {"embeddings": [{"values": [0.0] * memory_embed.DIM}]}
        if count is not None:
            body["usageMetadata"] = {"promptTokenCount": count}
        return httpx.Response(status, json=body if status == 200 else {"error": {"code": status}})
    real = httpx.AsyncClient
    monkeypatch.setattr(memory_embed.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(memory_embed, "_RETRY_DELAYS", (0.0, 0.0, 0.0))
    return sent


def test_a_query_embedding_is_booked_at_the_embedding_price(led, monkeypatch):
    _embed_http(monkeypatch, (200, 24))
    out, refused = _run(led, lambda: memory_embed._gemini(["rasi"], "query", "t", retries=False))
    assert len(out[0]) == memory_embed.DIM, (out, refused)
    [row] = _rows(led)
    assert row["role"] == "embedding" and row["state"] == "settled"
    assert row["actual_pico"] == usd_to_pico_ceil(Decimal("0.20") * 24 / 10**6)


def test_an_embedding_with_no_count_is_held(led, monkeypatch):
    _embed_http(monkeypatch, (200, None))
    _run(led, lambda: memory_embed._gemini(["rasi"], "query", "t", retries=False))
    assert [r["state"] for r in _rows(led)] == ["unresolved"]


def test_a_rate_limited_embedding_is_released_and_the_retry_booked(led, monkeypatch):
    """Reviewer repro 24 Dec: the 429 was held (wrapped in MemoryEmbedError) and stopped the client."""
    sent = _embed_http(monkeypatch, (429, None), (200, 24))
    out, refused = _run(led, lambda: memory_embed._gemini(["rasi"], "query", "t", retries=True))
    assert sent == [429, 200] and refused == () and len(out[0]) == memory_embed.DIM
    assert [r["state"] for r in _rows(led)][-1] == "settled" and not led.list_unresolved("t")


def test_every_embedding_attempt_is_booked_and_a_5xx_stops_the_retries(led, monkeypatch):
    """Reviewer repro 24 Dec: a 500 then a 200 inside one reservation booked only the 200."""
    sent = _embed_http(monkeypatch, (500, None), (200, 24))
    out, refused = _run(led, lambda: memory_embed._gemini(["rasi"], "query", "t", retries=True))
    assert sent == [500], sent                                   # the held 500 refuses the retry before sending
    assert [r["state"] for r in _rows(led)] == ["unresolved"]
    assert "held:aux_http_500" in refused, refused                # the engine stops this turn's reply on it


def test_outside_a_release_b_turn_nothing_is_booked(led, monkeypatch):
    """Card V1 agents, WhatsApp and every other legacy caller: unchanged."""
    _google(monkeypatch, (410, 96), (410, 96))
    assert asyncio.run(ai_reply._llm_chat(MSG, max_tokens=300, tenant_id="t")) == "ok"
    out, _ = _run(led, lambda: ai_reply._llm_chat(MSG, max_tokens=300, tenant_id="another-client"))
    assert out == "ok" and _rows(led) == []


def test_the_engine_refuses_the_reply_when_an_auxiliary_call_was_refused(led):
    from app.companion import engine

    async def go():
        with aux.turn(led, "t", "jothidar"):
            aux._TURN.get().refused.append("BudgetExceededError")
            with pytest.raises(engine.ReleaseBNotAvailable, match="auxiliary_refused"):
                engine._aux_refused_stop({"_release_b": object()})
            engine._aux_refused_stop({})                          # a legacy turn never stops here
    asyncio.run(go())


def test_the_real_gemini_client_is_booked_from_the_usage_google_returns(led, monkeypatch):
    """No fake above HTTP: gemini_client.gemini_chat_completion parses Google's answer and its usage."""
    from app.services import gemini_client
    monkeypatch.setattr(gemini_client, "require_tenant_setting", lambda *a: "test-key")
    bodies = [{"steps": [{"type": "model_output", "content": [{"type": "text", "text": "ok"}]}],
               "usage": {"total_input_tokens": 400, "total_output_tokens": 20, "total_thought_tokens": 30}},
              {"steps": [], "usage": {"total_input_tokens": 400}}]          # no output count

    def handler(request):
        return httpx.Response(200, json=bodies.pop(0))
    real = httpx.AsyncClient
    monkeypatch.setattr(gemini_client.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    _run(led, lambda: ai_reply._llm_chat(MSG, max_tokens=300, tenant_id="t"))
    _run(led, lambda: ai_reply._llm_chat(MSG, max_tokens=300, tenant_id="t"))
    first, second = _rows(led)
    assert first["state"] == "settled"
    assert first["actual_pico"] == usd_to_pico_ceil((Decimal("0.30") * 400 + Decimal("2.50") * 50) / 10**6)
    assert second["state"] == "unresolved" and second["error_code"] == "aux_missing_usage"


def test_error_chips_for_a_release_b_client_are_booked(led, monkeypatch):
    """Reviewer repro 24 Dec: the 503 path's chip embedding ran outside the booking, even with a 0 budget."""
    from app.companion import engine
    calls = []

    async def two(*a, **k):
        await memory_embed._gemini(["kalyanam eppo"], "query", "t", retries=False)
        calls.append(1)
        return ["a", "b"]
    monkeypatch.setattr(engine.chip_pair, "two", two)
    monkeypatch.setattr(engine, "_release_b_spend_blocked", lambda *a: False)
    monkeypatch.setattr(engine.release_b_runtime, "owns_agent", lambda *a: True)
    monkeypatch.setattr(engine.release_b_runtime, "get_runtime",
                        lambda: type("R", (), {"gateway": type("G", (), {"_ledger": led})()})())

    async def companion(*a):
        return {"id": "jothidar", "language": "en"}

    async def nobody(*a):
        return None
    monkeypatch.setattr(engine.store, "get_companion", companion)
    monkeypatch.setattr(engine.store, "find_end_user", nobody)
    sent = _embed_http(monkeypatch, (200, 24))
    asyncio.run(engine.error_chips("t", "jothidar", "u-1", "hello", "en"))
    assert calls and sent == [200] and [r["state"] for r in _rows(led)] == ["settled"]
    led.configure_budget("t", daily_limit_pico=0)                  # no budget left: nothing is sent
    sent.clear()
    asyncio.run(engine.error_chips("t", "jothidar", "u-1", "hello", "en"))
    assert sent == []


def test_a_held_auxiliary_charge_stops_the_reply_cleanly(led):
    from app.companion import engine

    async def go():
        with aux.turn(led, "t", "jothidar"):
            aux._TURN.get().held.append("aux_http_503")
            with pytest.raises(engine.ReleaseBNotAvailable, match="held:aux_http_503"):
                engine._aux_refused_stop({"_release_b": object()})
    asyncio.run(go())


from app.companion import chip_pair as _chip_pair   # noqa: E402
_REAL_SCHEDULE_SEED = _chip_pair._schedule_seed     # taken at import, before conftest switches it off


def test_the_background_starter_chip_call_started_in_a_turn_is_booked(led, monkeypatch):
    """The starter-set call runs in a background task that outlives the turn; it still books to this client."""
    chip_pair = _chip_pair
    monkeypatch.setattr(chip_pair, "_schedule_seed", _REAL_SCHEDULE_SEED)
    seen = _google(monkeypatch, (300, 120))
    monkeypatch.setattr(chip_pair, "_seeding", {})
    saved = []

    async def save(rows):
        saved.extend(rows)
    monkeypatch.setattr(chip_pair.store, "save_chips", save)

    async def go():
        with aux.turn(led, "t", "jothidar"):
            chip_pair._schedule_seed("t", {"id": "jothidar", "name": "Helper"}, "en")
        assert chip_pair._tasks, "the starter-set call was not started"
        await asyncio.gather(*list(chip_pair._tasks))
    asyncio.run(go())
    assert seen == [LITE]
    [row] = _rows(led)
    assert row["state"] == "settled" and row["operation_kind"] == "auxiliary"
    assert row["actual_pico"] == usd_to_pico_ceil((Decimal("0.30") * 300 + Decimal("2.50") * 120) / 10**6)
