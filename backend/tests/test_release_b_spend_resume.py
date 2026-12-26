"""A client halted by an overrun can be put back on purpose, on record, and only once nothing is held.

Reviewer repro (24 Dec): settling a held charge above its reservation set halted=1, the route said
"held_left 0" (calls resume), every later call was refused, and nothing in the app could lift the halt.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.companion.gateway.ledger import LedgerHaltedError, SpendingLedger
from app.dependencies.system_admin import get_system_admin
from app.routes import release_b_config

KW = dict(tenant_id="t", agent_id="a", request_id="q", role="reply", provider="google", route_id="direct_google",
          model_id="m", funding_source="customer_byok", estimated_pico=100)


@pytest.fixture
def api(tmp_path, monkeypatch):
    led = SpendingLedger(tmp_path / "ledger.db")
    led.configure_budget("t", daily_limit_pico=10**12)
    led.configure_budget("other", daily_limit_pico=10**12)
    monkeypatch.setattr(release_b_config, "_running_services", lambda: SimpleNamespace(ledger=led))
    app = FastAPI()
    app.include_router(release_b_config.operator_ai_policy_router, prefix="/api/v1/operator")
    app.dependency_overrides[get_system_admin] = lambda: {"user_id": "anril-admin-1"}
    return led, TestClient(app)


def _held(led, key="k1", tenant="t"):
    r = led.reserve(idempotency_key=key, **{**KW, "tenant_id": tenant})
    led.mark_unresolved(r.reservation_id)
    return r.reservation_id


def test_an_overrun_settlement_says_calls_stay_stopped_and_an_admin_can_resume_on_record(api):
    led, http = api
    rid = _held(led)
    r = http.post(f"/api/v1/operator/clients/t/ai-spend/held/{rid}/reconcile",
                  json={"action": "reconcile_actual", "actual_usd": "0.000000000101", "reason_code": "invoice_checked"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["held_left"] == 0 and body["halted"] is True and body["calls_resume"] is False, body
    with pytest.raises(LedgerHaltedError):
        led.reserve(idempotency_key="k2", **KW)
    status = http.get("/api/v1/operator/clients/t/ai-spend/status").json()
    assert status["halted"] and not status["calls_allowed"], status

    r = http.post("/api/v1/operator/clients/t/ai-spend/resume", json={"reason_code": "price_table_fixed"})
    assert r.status_code == 200 and r.json()["calls_allowed"], r.text
    led.reserve(idempotency_key="k3", **KW)                       # calls work again
    events = http.get("/api/v1/operator/clients/t/ai-spend/status").json()["admin_events"]
    assert events[0]["action"] == "clear_halt" and events[0]["actor_id"] == "anril-admin-1"
    assert events[0]["reason_code"] == "price_table_fixed" and events[0]["previous_reason"] == "overrun"


def test_resume_is_refused_while_a_charge_is_held_and_when_nothing_is_halted(api):
    led, http = api
    assert http.post("/api/v1/operator/clients/t/ai-spend/resume",
                     json={"reason_code": "just_because"}).json()["detail"]["code"] == "not_halted"
    first, second = (led.reserve(idempotency_key=k, **KW).reservation_id for k in ("k1", "k4"))
    led.mark_unresolved(first)
    led.mark_unresolved(second)                                 # two calls in flight both went uncertain
    rid = first
    http.post(f"/api/v1/operator/clients/t/ai-spend/held/{rid}/reconcile",
              json={"action": "reconcile_actual", "actual_usd": "0.000000000101", "reason_code": "invoice_checked"})
    r = http.post("/api/v1/operator/clients/t/ai-spend/resume", json={"reason_code": "price_table_fixed"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "charges_still_held", r.text
    assert led.is_halted("t")


def test_one_clients_halt_never_stops_another_client(api):
    led, http = api
    rid = _held(led)
    http.post(f"/api/v1/operator/clients/t/ai-spend/held/{rid}/reconcile",
              json={"action": "reconcile_actual", "actual_usd": "0.000000000101", "reason_code": "invoice_checked"})
    assert led.is_halted("t") and not led.is_halted("other")
    led.reserve(idempotency_key="o1", **{**KW, "tenant_id": "other"})
