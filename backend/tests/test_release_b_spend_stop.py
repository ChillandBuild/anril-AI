"""A Release B client that is halted or has a held charge spends nothing on a turn.

Reviewer repro (24 Dec): with one charge held, three turns each refused the reply but still paid for a
knowledge-base rewrite and search (3 LLM calls, 3 searches), and a 503's error chips paid for an embedding.
"""

from __future__ import annotations

import asyncio

import pytest

from app.companion import engine, release_b_runtime
from tests.conftest import *  # noqa: F401,F403
from tests.test_release_b_reply_parity import REAL_SHARED_REWRITE, _say, parity  # noqa: F401
from tests.test_release_b_runtime_e2e import _test_only_prices, rb_env  # noqa: F401


def _ledger():
    return release_b_runtime.get_runtime().gateway._ledger


def _hold_one_charge():
    led = _ledger()
    r = led.reserve(idempotency_key="held-1", tenant_id="t-jothidar", agent_id="jothidar", request_id="x",
                    role="reply", provider="google", route_id="direct_google", model_id="google/gemini-3.8-flash",
                    funding_source="customer_byok", estimated_pico=1)
    led.mark_unresolved(r.reservation_id)
    return r.reservation_id


def _halt():
    led = _ledger()
    r = led.reserve(idempotency_key="over-1", tenant_id="t-jothidar", agent_id="jothidar", request_id="y",
                    role="reply", provider="google", route_id="direct_google", model_id="google/gemini-3.8-flash",
                    funding_source="customer_byok", estimated_pico=100)
    led.mark_unresolved(r.reservation_id)
    led.reconcile(r.reservation_id, action="reconcile_actual", actor_id="adm", reason_code="invoice",
                  actual_pico=101)                                     # booked above the reservation: halted
    assert led.is_halted("t-jothidar") and not led.list_unresolved("t-jothidar")


def _refused() -> str:
    with pytest.raises(engine.ReleaseBNotAvailable) as exc:
        _say()
    return str(exc.value)


def _counts(p):
    return len(p["transport"].calls), len(p["legacy_llm_calls"]), len(p["state"]["kb"]), len(p["state"]["embed"])


@pytest.mark.parametrize("stop", [_hold_one_charge, _halt], ids=["charge_held", "halted"])
def test_a_stopped_client_spends_nothing_on_knowledge_rewrite_or_chips(parity, monkeypatch, stop):
    monkeypatch.setattr(engine, "_shared_rewrite", REAL_SHARED_REWRITE)
    parity["agent"](knowledge_collection_id="col", full_main_resource=True)
    _say()                                                              # a normal turn spends as usual
    assert parity["legacy_llm_calls"] and parity["state"]["kb"]
    stop()
    before = _counts(parity)
    reasons = {_refused() for _ in range(3)}
    assert _counts(parity) == before, (before, _counts(parity))
    assert reasons == ({"charges_held:1"} if stop is _hold_one_charge else {"spending_halted:overrun"}), reasons


def test_error_chips_for_a_stopped_client_make_no_call(parity, monkeypatch):
    parity["agent"]()
    _say()
    _hold_one_charge()

    async def nobody(*a, **k):
        return None
    monkeypatch.setattr(engine.store, "find_end_user", nobody)
    before = _counts(parity)
    chips = asyncio.run(engine.error_chips("t-jothidar", "jothidar", "u-1", "hello", "en"))
    assert len(chips) == 2 and _counts(parity) == before


def test_settling_the_held_charge_lets_the_next_turn_spend_again(parity, monkeypatch):
    monkeypatch.setattr(engine, "_shared_rewrite", REAL_SHARED_REWRITE)
    parity["agent"](knowledge_collection_id="col", full_main_resource=True)
    rid = _hold_one_charge()
    before = _counts(parity)
    _refused()
    assert _counts(parity) == before
    _ledger().reconcile(rid, action="accept_full", actor_id="adm", reason_code="checked")
    _say()
    assert _counts(parity)[2] > before[2]                                # the knowledge search ran
