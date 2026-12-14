"""GET /operator/clients/{id}/health: channel and WhatsApp token status on the Health tab.

Not connected is "not_configured" whatever the message history says, and only a token rejected
in the last 48 hours counts as broken, for the channel it was rejected on."""
from datetime import datetime, timedelta, timezone

from app.routes.operator import client_health
from tests.fake_supabase import FakeSupabase

WHATSAPP = {"meta_phone_number_id": "1", "meta_access_token": "tok"}
INSTAGRAM = {"instagram_page_id": "2", "instagram_access_token": "tok"}


def _health(monkeypatch, *, settings, inbound=(), rejected=None, hours_ago=1,
            features=("whatsapp", "instagram", "facebook", "telegram")):
    db = FakeSupabase()
    now = datetime.now(timezone.utc)
    db.add("tenants", id="t1", enabled_features=list(features))
    for key, value in settings.items():
        db.add("app_settings", tenant_id="t1", key=key, value=value)
    for channel in inbound:
        db.add("messages", tenant_id="t1", direction="inbound", channel=channel, created_at=now.isoformat())
    if rejected:
        db.add("incidents", tenant_id="t1", type="token_invalid", detail={"channel": rejected},
               created_at=(now - timedelta(hours=hours_ago)).isoformat())
    monkeypatch.setattr("app.routes.operator.get_supabase", lambda: db)
    result = client_health("t1", _admin={})
    return {c: v["status"] for c, v in result["channels"].items()}, result["token_status"]


def test_never_connected_channel_is_not_configured(monkeypatch):
    channels, token = _health(monkeypatch, settings={**WHATSAPP, "telegram_bot_token": ""}, inbound=["whatsapp"])
    assert channels == {"whatsapp": "healthy", "instagram": "not_configured",
                        "facebook": "not_configured", "telegram": "not_configured"}
    assert token == "valid"


def test_disconnected_channel_with_old_messages_is_not_configured(monkeypatch):
    channels, token = _health(monkeypatch, settings={}, inbound=["whatsapp"])
    assert channels["whatsapp"] == "not_configured"
    assert token == "not_set"


def test_old_incident_does_not_mark_the_token_expired(monkeypatch):
    channels, token = _health(monkeypatch, settings=WHATSAPP, inbound=["whatsapp"], rejected="whatsapp", hours_ago=49)
    assert (channels["whatsapp"], token) == ("healthy", "valid")


def test_rejected_whatsapp_token_is_expired_and_unhealthy(monkeypatch):
    channels, token = _health(monkeypatch, settings=WHATSAPP, inbound=["whatsapp"], rejected="whatsapp")
    assert (channels["whatsapp"], token) == ("unhealthy", "expired")


def test_rejected_instagram_token_marks_instagram_not_whatsapp(monkeypatch):
    channels, token = _health(monkeypatch, settings={**WHATSAPP, **INSTAGRAM},
                              inbound=["whatsapp", "instagram"], rejected="instagram")
    assert (channels["whatsapp"], channels["instagram"], token) == ("healthy", "unhealthy", "valid")


def test_connected_channel_that_never_got_a_message_is_not_a_fault(monkeypatch):
    channels, _ = _health(monkeypatch, settings=INSTAGRAM)
    assert channels["instagram"] == "no_messages"


def test_rejected_token_wins_over_no_messages(monkeypatch):
    channels, _ = _health(monkeypatch, settings=INSTAGRAM, rejected="instagram")
    assert channels["instagram"] == "unhealthy"


def test_switched_off_channel_is_not_configured(monkeypatch):
    channels, _ = _health(monkeypatch, settings=WHATSAPP, inbound=["whatsapp"], features=("telecalling",))
    assert channels["whatsapp"] == "not_configured"
