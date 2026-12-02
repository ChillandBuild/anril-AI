"""Campaign follow-ups API (migration 358). Design: docs/superpowers/specs/2026-12-01-campaign-followups-design.md"""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.dependencies.tenant import get_tenant_and_role
from app.routes import campaign_followups as routes
from app.services import lead_reply_followups as svc
from tests.fake_supabase import FakeSupabase

T, OTHER = "t1", "t2"
NOW = datetime(2026, 11, 30, 6, 30, tzinfo=timezone.utc)
URL = "/api/v1/campaign-followups"
FIRE = datetime(2026, 11, 27, 5, 8, tzinfo=timezone.utc)  # 27 Nov, 10:38 AM IST


def iso(dt):
    return dt.isoformat()


@pytest.fixture
def db():
    return FakeSupabase()


@pytest.fixture
def client(db):
    app = FastAPI()
    app.include_router(routes.router, prefix=URL)
    app.dependency_overrides[get_tenant_and_role] = lambda: {"tenant_id": T, "role": "owner", "permissions": []}
    settings = {"quiet_enabled": True, "quiet_start": "21:00", "quiet_end": "09:00", "daily_cap": 3}
    with patch.object(routes, "get_supabase", return_value=db),          patch.object(svc, "read_settings", return_value=settings), \
         patch.object(routes.lead_reply, "template_status",
                      side_effect=lambda _db, _t, name: "APPROVED" if name == "promo" else "PENDING"):
        yield TestClient(app)


def _step(minutes, kind="text", **kw):
    return {"delay_minutes": minutes, "message_type": kind,
            "message_content": kw.get("message_content", "Still need help?" if kind == "text" else None),
            "template_name": kw.get("template_name", "promo" if kind == "template" else None),
            "template_variables": [], "fallback_template_name": None, "fallback_template_variables": []}


def _broadcast(db, tenant=T, status="done", fire=FIRE, result='{"sent": 34, "failed": 0}', name="diwali"):
    return db.add("scheduled_broadcasts", tenant_id=tenant, template_name=name, status=status, fire_at=iso(fire),
                  result=result, recipient_count=40, created_at=iso(fire))


def _body(bid, **kw):
    body = {"name": "After diwali", "enabled": True, "target_segments": ["A", "B"], "target_sources": [],
            "target_group_id": None, "stop_on_booked": True, "stop_on_lost": True, "steps": [_step(120)],
            "broadcast_id": bid, "clock": "our_last", "after_done": "hand_back"}
    body.update(kw)
    return body


def _fu(db, bid, tenant=T):
    return db.add("campaign_followups", tenant_id=tenant, name="F", enabled=True, enabled_at=iso(NOW),
                  created_at=iso(NOW), broadcast_id=bid, clock="our_last", after_done="hand_back",
                  target_segments=["A"], target_sources=[], target_group_id=None, stop_on_booked=True,
                  stop_on_lost=True, steps=[_step(60)])


def test_create_and_list_newest_first_with_label(client, db):
    b = _broadcast(db)
    with patch.object(svc, "utcnow", return_value=NOW):
        first = client.post(URL, json=_body(b["id"], name="First"))
    assert first.status_code == 200, first.text
    with patch.object(svc, "utcnow", return_value=NOW + timedelta(minutes=1)):
        client.post(URL, json=_body(b["id"], name="Second", clock="last_reply", after_done="restart"))
    db.add("campaign_followup_sends", tenant_id=T, followup_id=first.json()["id"], lead_id="l1", step_index=0,
           cycle_at=iso(NOW), status="sent", created_at=iso(NOW))
    db.add("campaign_followup_sends", tenant_id=T, followup_id=first.json()["id"], lead_id="l1", step_index=1,
           cycle_at=iso(NOW), status="failed", created_at=iso(NOW))
    r = client.get(URL)
    data = r.json()["data"]
    assert [f["name"] for f in data] == ["Second", "First"]
    assert data[1]["sent_count"] == 1 and data[1]["broadcast_label"] == "diwali · 27 Nov, 10:38 AM · 34 people"
    assert (data[0]["clock"], data[0]["after_done"], data[0]["broadcast_id"]) == ("last_reply", "restart", b["id"])
    assert r.json()["settings"]["daily_cap"] == 3
    scheduled = _broadcast(db, status="scheduled", fire=FIRE + timedelta(days=1), name="later")
    fu = client.post(URL, json=_body(scheduled["id"])).json()
    assert fu["broadcast_label"] == "later · 28 Nov, 10:38 AM (scheduled)"


@pytest.mark.parametrize("bid", ["missing", "other", "junk", ""])
def test_refuses_missing_or_foreign_broadcast(client, db, bid):
    theirs = _broadcast(db, tenant=OTHER)
    pick = {"missing": "00000000-0000-0000-0000-000000000001", "other": theirs["id"], "junk": "nope", "": ""}[bid]
    r = client.post(URL, json=_body(pick))
    assert r.status_code == 400 and r.json()["detail"] == "Pick a broadcast"


def test_text_step_past_a_day_says_from_the_clock(client, db):
    b = _broadcast(db)
    r = client.post(URL, json=_body(b["id"], steps=[_step(1440)]))
    assert r.status_code == 400 and "after our last message" in r.json()["detail"]
    r = client.post(URL, json=_body(b["id"], steps=[_step(1440)], clock="last_reply"))
    assert r.status_code == 400 and "after their last reply" in r.json()["detail"]
    r = client.post(URL, json=_body(b["id"], steps=[_step(1440)], clock="both"))
    assert r.status_code == 400 and "after their last message or ours (whichever came last)" in r.json()["detail"]
    assert client.post(URL, json=_body(b["id"], steps=[_step(1440, "template")])).status_code == 200


def test_changing_broadcast_or_clock_resets_enabled_at(client, db):
    b1, b2 = _broadcast(db), _broadcast(db, name="holi")
    with patch.object(svc, "utcnow", return_value=NOW):
        fid = client.post(URL, json=_body(b1["id"])).json()["id"]

    def stamp():
        return db.rows("campaign_followups")[0]["enabled_at"]

    t1 = iso(NOW + timedelta(days=1))
    with patch.object(svc, "utcnow", return_value=NOW + timedelta(days=1)):
        client.put(f"{URL}/{fid}", json=_body(b1["id"], name="Renamed"))
    assert stamp() != t1  # a plain edit keeps it
    with patch.object(svc, "utcnow", return_value=NOW + timedelta(days=1)):
        client.put(f"{URL}/{fid}", json=_body(b2["id"]))
    assert stamp() == t1
    t2 = iso(NOW + timedelta(days=2))
    with patch.object(svc, "utcnow", return_value=NOW + timedelta(days=2)):
        client.put(f"{URL}/{fid}", json=_body(b2["id"], clock="last_reply"))
    assert stamp() == t2
    t3 = iso(NOW + timedelta(days=3))
    with patch.object(svc, "utcnow", return_value=NOW + timedelta(days=3)):
        client.put(f"{URL}/{fid}", json=_body(b2["id"], clock="last_reply", enabled=False))
        assert stamp() == t2
        client.put(f"{URL}/{fid}", json=_body(b2["id"], clock="last_reply", enabled=True))
    assert stamp() == t3


def test_broadcasts_list_skips_cancelled(client, db):
    keep = _broadcast(db, name="a", fire=FIRE)
    newer = _broadcast(db, name="b", status="scheduled", fire=FIRE + timedelta(days=2))
    _broadcast(db, name="c", status="cancelled")
    _broadcast(db, name="d", status="failed")
    _broadcast(db, name="e", tenant=OTHER)
    data = client.get(f"{URL}/broadcasts").json()["data"]
    assert [d["id"] for d in data] == [newer["id"], keep["id"]]
    assert data[1]["label"] == "a · 27 Nov, 10:38 AM · 34 people"


def test_history_shows_meta_status_and_why(client, db):
    b = _broadcast(db)
    fu = _fu(db, b["id"])
    lead = db.add("leads", tenant_id=T, name="Asha", phone="9199")

    def send(i, status, mid=None, reason=None):
        db.add("campaign_followup_sends", tenant_id=T, followup_id=fu["id"], lead_id=lead["id"], step_index=i,
               cycle_at=iso(NOW), status=status, reason=reason, what="Your text", meta_message_id=mid,
               created_at=iso(NOW + timedelta(minutes=i)))
    send(0, "sent", "m1")
    send(1, "sent_fallback", "m2")
    send(2, "sent", "m3")
    send(3, "failed", reason="opted_out")
    send(4, "skipped_window", reason="More than 24 hours since their last message, so WhatsApp needs an approved template")
    db.add("messages", tenant_id=T, meta_message_id="m1", delivery_status="read")
    db.add("messages", tenant_id=T, meta_message_id="m2", delivery_status="failed", delivery_error_code="131049",
           delivery_error_title="Message undeliverable")
    db.add("messages", tenant_id=T, meta_message_id="m3", delivery_status="sent")
    rows = {r["step_number"]: r for r in client.get(f"{URL}/{fu['id']}/history").json()["data"]}
    assert (rows[1]["status"], rows[1]["why"]) == ("read", None)
    assert rows[2]["status"] == "not_sent" and "Meta held it back" in rows[2]["why"]
    assert (rows[3]["status"], rows[3]["why"]) == ("sent", None)
    assert rows[4]["status"] == "not_sent" and rows[4]["why"]
    assert rows[5]["status"] == "skipped" and "24 hours" in rows[5]["why"]
    assert rows[1]["lead_name"] == "Asha" and rows[1]["what"] == "Your text"


def test_history_25_a_page(client, db):
    fu = _fu(db, _broadcast(db)["id"])
    for i in range(30):
        db.add("campaign_followup_sends", tenant_id=T, followup_id=fu["id"], lead_id="l1", step_index=i % 5,
               cycle_at=iso(NOW), status="sent", created_at=iso(NOW + timedelta(minutes=i)))
    p1 = client.get(f"{URL}/{fu['id']}/history").json()
    assert p1["total"] == 30 and p1["per_page"] == 25 and len(p1["data"]) == 25 and p1["page"] == 1
    assert p1["data"][0]["sent_at"] == iso(NOW + timedelta(minutes=29))
    assert len(client.get(f"{URL}/{fu['id']}/history?page=2").json()["data"]) == 5


def test_another_businesss_follow_up_is_not_found(client, db):
    theirs = _fu(db, _broadcast(db, tenant=OTHER)["id"], tenant=OTHER)
    mine = _broadcast(db)["id"]
    assert client.put(f"{URL}/{theirs['id']}", json=_body(mine)).status_code == 404
    assert client.delete(f"{URL}/{theirs['id']}").status_code == 404
    assert client.get(f"{URL}/{theirs['id']}/history").status_code == 404


def test_clock_takes_three_values_and_forms_are_validated(client, db):
    b = _broadcast(db)
    db.add("meta_lead_forms", tenant_id=T, form_id="f1", name="Diwali form", status="ACTIVE")
    db.add("meta_lead_forms", tenant_id=OTHER, form_id="f9", name="Theirs", status="ACTIVE")
    assert client.post(URL, json=_body(b["id"], clock="broadcast")).status_code == 422
    r = client.post(URL, json=_body(b["id"], clock="both", target_sources=["instant_forms"], target_form_ids=["f1"]))
    assert r.status_code == 200, r.text
    assert (r.json()["clock"], r.json()["target_form_ids"]) == ("both", ["f1"])
    r = client.post(URL, json=_body(b["id"], target_sources=["instant_forms"], target_form_ids=["f9"]))
    assert r.status_code == 400 and r.json()["detail"] == "Pick one of your own forms"
    r = client.post(URL, json=_body(b["id"], target_sources=["whatsapp"], target_form_ids=["f1"]))
    assert r.status_code == 200 and r.json()["target_form_ids"] == []


def test_history_shows_waiting_and_skipped_with_words(client, db):
    fu = _fu(db, _broadcast(db)["id"])
    lead = db.add("leads", tenant_id=T, name="Asha", phone="9199")

    def send(i, status, code=None, reason=None):
        db.add("campaign_followup_sends", tenant_id=T, followup_id=fu["id"], lead_id=lead["id"], step_index=i,
               cycle_at=iso(NOW), status=status, reason_code=code, reason=reason, what="Your text",
               created_at=iso(NOW + timedelta(minutes=i)))
    send(0, "waiting", "daily_cap")
    send(1, "skipped", "bought")
    send(2, "skipped_window", reason="old text")
    send(3, "waiting", "taken")
    rows = {r["step_number"]: r for r in client.get(f"{URL}/{fu['id']}/history").json()["data"]}
    assert (rows[1]["status"], rows[1]["why"]) == ("waiting", "Daily limit reached today")
    assert (rows[2]["status"], rows[2]["why"]) == ("skipped", "Bought after this follow-up started")
    assert (rows[3]["status"], rows[3]["why"]) == ("skipped", "They hadn't written in 24 hours and there's no backup template")
    assert rows[4]["status"] == "waiting" and "is following up this lead" in rows[4]["why"]
