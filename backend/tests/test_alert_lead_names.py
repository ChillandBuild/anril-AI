"""Alerts name a customer the way the app does: the name, else the WhatsApp @username, else the phone.
Never "Unknown": a lead with no saved name still has one of the other two."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_supabase import FakeSupabase  # noqa: E402

from app.services import alert_events, ai_reply  # noqa: E402
from app.services.wa_identity import lead_label  # noqa: E402

T = "t1"
NOW = datetime(2026, 12, 11, 8, 0, tzinfo=timezone.utc)


def test_label_prefers_name_then_username_then_phone():
    assert lead_label({"name": " Priya ", "wa_username": "priya_k", "phone": "+919876543210"}) == "Priya"
    assert lead_label({"name": "", "wa_username": "priya_k", "phone": "+919876543210"}) == "@priya_k"
    assert lead_label({"name": None, "wa_username": None, "phone": "+919876543210"}) == "+919876543210"


def test_label_with_nothing_saved_uses_the_given_fallback():
    assert lead_label({}, "a customer") == "a customer"
    assert lead_label(None) == "A customer"


def _lead_db(**lead) -> FakeSupabase:
    db = FakeSupabase()
    db.add("leads", id="L1", tenant_id=T, **lead)
    return db


def test_new_handover_alert_names_a_nameless_lead_by_phone(monkeypatch):
    db = _lead_db(name=None, wa_username=None, phone="+919876543210", blocked_at=None)
    pool = []
    monkeypatch.setattr("app.services.notify.notify_pool", lambda *a, **k: pool.append(a))
    monkeypatch.setattr("app.services.whatsapp_notify.queue_escalation_whatsapp_alert", lambda *a, **k: None)
    ai_reply._trigger_chat_escalation("L1", "asked for a human", T, None, db)
    body = pool[0][3]
    assert body.startswith("+919876543210 needs a human")
    assert "Unknown" not in body


def test_new_handover_alert_names_a_username_lead(monkeypatch):
    db = _lead_db(name="", wa_username="priya_k", phone=None, blocked_at=None)
    pool = []
    monkeypatch.setattr("app.services.notify.notify_pool", lambda *a, **k: pool.append(a))
    monkeypatch.setattr("app.services.whatsapp_notify.queue_escalation_whatsapp_alert", lambda *a, **k: None)
    ai_reply._trigger_chat_escalation("L1", "asked for a human", T, None, db)
    assert pool[0][3].startswith("@priya_k needs a human")


def test_hot_customer_alert_names_a_nameless_lead_by_phone():
    db = FakeSupabase()
    db.add("tenant_users", tenant_id=T, user_id="owner", role="owner", role_id=None)
    since = (NOW - timedelta(minutes=45)).isoformat()
    db.add("leads", id="L1", tenant_id=T, name=None, wa_username=None, phone="+919876543210", segment="A",
           assigned_to=None, last_inbound_at=since, deleted_at=None, converted_at=None, lost_at=None)
    rows = [{"lead_id": "L1", "waiting_since": since}]
    with patch("app.services.home_today._needs_you_rows", return_value=rows), \
         patch("app.services.notify.notify_user") as bell:
        alert_events.sweep_hot_leads(db, NOW)
    assert bell.call_args.args[4] == "+919876543210 wrote 45 minutes ago and has no reply yet."


def test_claim_banner_pool_names_a_username_lead(monkeypatch):
    import asyncio
    from app.routes import notifications as routes
    db = FakeSupabase()
    # The fake has no joins, so the row carries the `leads(...)` embed the real query returns.
    db.add("chat_handovers", id="h1", tenant_id=T, lead_id="L1", status="pending", assigned_to=None,
           reason="asked for a human", opened_at=NOW.isoformat(),
           leads={"name": None, "wa_username": "priya_k", "phone": None})
    monkeypatch.setattr(routes, "get_supabase", lambda: db)
    items = asyncio.run(routes.list_pool_items(tenant_id=T))["data"]
    assert items[0]["lead_name"] == "@priya_k"
