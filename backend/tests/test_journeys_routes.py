"""Journeys API (docs/plans/journeys-engine-step-1.md, section F)."""
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.dependencies.tenant import get_tenant_and_role
from app.routes import journeys as routes
from app.services import journeys as svc
from app.services import rbac
from tests.fake_supabase import FakeSupabase

T, OTHER = "t1", "t2"
URL = "/api/v1/journeys"


@pytest.fixture
def db():
    return FakeSupabase()


@pytest.fixture
def who():
    return {"tenant_id": T, "role": "owner", "permissions": [], "user_id": "u1"}


@pytest.fixture
def client(db, who):
    app = FastAPI()
    app.include_router(routes.router, prefix=URL)
    app.dependency_overrides[get_tenant_and_role] = lambda: who
    routes._test_limiter.reset()
    with patch.object(routes, "get_supabase", return_value=db), \
         patch.object(svc, "template_status", return_value="APPROVED"), \
         patch.object(routes, "daily_limit") as limit:
        limit.cap.return_value = 3
        limit.MAX_CAP = 10
        limit.set_cap.side_effect = lambda tenant_id, value: value
        c = TestClient(app)
        c.limit = limit
        yield c


def body(**kw):
    b = {"name": "After the visit", "trigger": "booking_came",
         "steps": [{"delay_minutes": 60, "message_type": "text", "message_content": "Thanks for coming!",
                    "fallback_template_name": "thanks"}]}
    b.update(kw)
    return b


def as_member(who, *perms):
    who.update(role="member", permissions=list(perms))


def test_permissions_are_in_the_catalog():
    assert {"journeys.view", "journeys.manage"} <= set(rbac.ALL_PERMISSION_KEYS)


def test_view_can_list_but_not_create(client, who):
    as_member(who, "journeys.view")
    assert client.get(URL).status_code == 200
    assert client.get(f"{URL}/triggers").json()["data"][0]["key"] == "booking_came"
    assert client.post(URL, json=body()).status_code == 403


def test_no_permission_sees_nothing(client, who):
    as_member(who, "leads.view")
    assert client.get(URL).status_code == 403


def test_manage_can_create_edit_delete(client, who, db):
    as_member(who, "journeys.manage")
    made = client.post(URL, json=body())
    assert made.status_code == 200 and made.json()["enabled"] is False and made.json()["tenant_id"] == T
    jid = made.json()["id"]
    on = client.patch(f"{URL}/{jid}", json=body(enabled=True))
    assert on.status_code == 200 and on.json()["enabled"] is True
    assert client.get(URL).json()["data"][0]["in_it_now"] == 0
    assert client.delete(f"{URL}/{jid}").status_code == 200
    assert db.rows("journeys") == []


def test_bad_journey_is_a_400_in_plain_words(client):
    r = client.post(URL, json=body(steps=[]))
    assert r.status_code == 400 and r.json()["detail"] == "Add at least one step"


def test_body_tenant_id_is_ignored(client, db):
    r = client.post(URL, json={**body(), "tenant_id": OTHER})
    assert r.status_code == 200 and db.rows("journeys")[0]["tenant_id"] == T


def test_other_tenants_journey_is_404(client, db):
    theirs = db.add("journeys", tenant_id=OTHER, name="Theirs", trigger="booking_came", steps=[], enabled=True,
                    version=1, trigger_filter={})
    run = db.add("journey_runs", tenant_id=OTHER, journey_id=theirs["id"], lead_id="l1", status="running",
                 steps=[], test_phone=None)
    assert client.patch(f"{URL}/{theirs['id']}", json=body()).status_code == 404
    assert client.delete(f"{URL}/{theirs['id']}").status_code == 404
    assert client.get(f"{URL}/{theirs['id']}/runs").status_code == 404
    assert client.post(f"{URL}/{theirs['id']}/test", json={"phone": "9876543210"}).status_code == 404
    assert client.post(f"{URL}/runs/{run['id']}/stop").status_code == 404
    assert db.rows("journey_runs")[0]["status"] == "running"


def test_runs_list_who_is_in_it_with_history(client, db):
    jid = client.post(URL, json=body()).json()["id"]
    lead = db.add("leads", tenant_id=T, name="Asha", phone="919800000001")
    run = db.add("journey_runs", tenant_id=T, journey_id=jid, lead_id=lead["id"], status="running", next_index=1,
                 steps=body()["steps"], test_phone=None, next_at=datetime(2026, 12, 22, tzinfo=timezone.utc).isoformat())
    db.add("journey_sends", tenant_id=T, run_id=run["id"], journey_id=jid, lead_id=lead["id"], step_index=0,
           status="sent", what="Your text")
    data = client.get(f"{URL}/{jid}/runs").json()["data"]
    assert data[0]["lead_name"] == "Asha" and data[0]["history"][0]["status"] == "sent"


def test_stop_run_ends_it(client, db):
    jid = client.post(URL, json=body()).json()["id"]
    run = db.add("journey_runs", tenant_id=T, journey_id=jid, lead_id="l1", status="running", steps=[],
                 test_phone=None)
    assert client.post(f"{URL}/runs/{run['id']}/stop").status_code == 200
    assert db.rows("journey_runs")[0]["status"] == "stopped"
    assert client.post(f"{URL}/runs/{run['id']}/stop").status_code == 404


def test_test_send_limited_5_a_minute_20_a_day(client, db):
    jid = client.post(URL, json=body()).json()["id"]
    assert client.post(f"{URL}/{jid}/test", json={"phone": "12"}).status_code == 422
    for _ in range(5):
        assert client.post(f"{URL}/{jid}/test", json={"phone": "9876543210"}).status_code == 200
    assert client.post(f"{URL}/{jid}/test", json={"phone": "9876543210"}).status_code == 429
    tests = [r for r in db.rows("journey_runs") if r.get("test_phone")]
    assert len(tests) == 5 and all(r["test_phone"].endswith("9876543210") for r in tests)
    audits = [r for r in db.rows("app_audit_logs") if r["action"] == routes.TEST_AUDIT_ACTION]
    assert len(audits) == 5 and audits[0]["metadata"]["phone_last4"] == "3210"
    routes._test_limiter.reset()
    for a in audits:                       # the fake stamps new rows in January
        a["created_at"] = datetime.now(timezone.utc).isoformat()
    for _ in range(15):
        db.add("app_audit_logs", tenant_id=T, action=routes.TEST_AUDIT_ACTION,
               created_at=datetime.now(timezone.utc).isoformat())
    r = client.post(f"{URL}/{jid}/test", json={"phone": "9876543210"})
    assert r.status_code == 429 and "20" in r.json()["detail"]


def test_view_can_read_limit_only_manage_can_change_it(client, who):
    as_member(who, "journeys.view")
    assert client.get(f"{URL}/settings").json() == {"daily_cap": 3, "max_cap": 10}
    assert client.put(f"{URL}/settings", json={"daily_cap": 5}).status_code == 403
    as_member(who, "journeys.manage")
    assert client.put(f"{URL}/settings", json={"daily_cap": 5}).json()["daily_cap"] == 5
    client.limit.set_cap.side_effect = ValueError("The daily limit is from 1 to 10")
    r = client.put(f"{URL}/settings", json={"daily_cap": 50})
    assert r.status_code == 400 and r.json()["detail"] == "The daily limit is from 1 to 10"


def test_stop_on_ordered_and_call_note_are_saved(client, db):
    call = {"delay_minutes": 0, "message_type": "call", "note": "Ask how it went"}
    r = client.post(URL, json={**body(), "trigger": "order_delivered", "stop_on_ordered": False, "steps": [call]})
    assert r.status_code == 200
    saved = db.rows("journeys")[0]
    assert saved["stop_on_ordered"] is False and saved["steps"][0]["note"] == "Ask how it went"
