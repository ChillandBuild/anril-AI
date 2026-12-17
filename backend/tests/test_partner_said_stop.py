"""Partner door (the client's own app, e.g. AstroTamil) and Customers > Said stop.

A number on Said stop (leads.opted_out) in this business gets no MARKETING template from the
partner door, in either mode (template_code or event). UTILITY and AUTHENTICATION templates
(OTP, receipts) still go, like Anril's own payment messages. A template with no category is
treated as marketing. Live case, 12-17 Dec 2026: three AstroTamil marketing templates reached
people who had replied STOP. Reverses the 2026-10-08 "no opt-out check" for the partner door."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from tests.fake_supabase import FakeSupabase
from tests.test_partner_events import PNID, TENANT, OTHER, _event_body, _post, _rule, _template

PHONE = "+919876543210"


def _db(mode: str) -> FakeSupabase:
    d = FakeSupabase()
    d.add("phone_numbers", tenant_id=TENANT, role="primary", meta_phone_number_id=PNID)
    if mode == "event":
        d.add("app_settings", tenant_id=TENANT, key="partner_send_mode", value="event", is_secret=False)
    return d


def _send(db, mode: str, category: str | None = "MARKETING", phone: str = "919876543210"):
    """One partner call in the given mode for a template of this category."""
    extra = {} if category is None else {"category": category}
    t = _template(db, **extra)
    if mode == "event":
        _rule(db, "purchased", t, variables=[{"source": "first_name", "fallback": "there"},
                                             {"source": "extra", "key": "order_id"}])
        body = _event_body(phone=phone)
    else:
        body = {"tenant_id": TENANT, "template_code": "407940", "phone": phone,
                "variables": ["Rajan", "#5412"], "reference": "question:5412"}
    return _post(body, db)


MODES = ["template", "event"]


@pytest.mark.parametrize("mode", MODES)
def test_marketing_template_to_a_number_that_said_stop_is_not_sent(mode):
    db = _db(mode)
    db.add("leads", tenant_id=TENANT, phone=PHONE, opted_out=True)
    res, send = _send(db, mode)
    assert res.status_code == 409
    assert res.json() == {"ok": False, "code": "recipient_opted_out",
                          "error": "This person asked for no more messages (Customers > Said stop)"}
    send.assert_not_awaited()
    [row] = db.rows("auto_message_sends")
    assert row["status"] == "skipped" and row["reason"] == "opted_out" and row["phone"] == PHONE
    assert db.rows("messages") == []


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("category", ["UTILITY", "AUTHENTICATION", "utility"])
def test_utility_and_otp_templates_still_reach_a_number_that_said_stop(mode, category):
    db = _db(mode)
    db.add("leads", tenant_id=TENANT, phone=PHONE, opted_out=True)
    res, send = _send(db, mode, category=category)
    assert res.status_code == 200
    send.assert_awaited_once()


@pytest.mark.parametrize("mode", MODES)
def test_a_template_with_no_category_counts_as_marketing(mode):
    db = _db(mode)
    db.add("leads", tenant_id=TENANT, phone=PHONE, opted_out=True)
    res, send = _send(db, mode, category=None)
    assert res.status_code == 409 and res.json()["code"] == "recipient_opted_out"
    send.assert_not_awaited()


@pytest.mark.parametrize("mode", MODES)
def test_a_lead_saved_without_the_plus_still_blocks(mode):
    """3 live leads are stored as digits only; the same person must not slip through."""
    db = _db(mode)
    db.add("leads", tenant_id=TENANT, phone="919876543210", opted_out=True)
    res, send = _send(db, mode)
    assert res.status_code == 409
    send.assert_not_awaited()


@pytest.mark.parametrize("mode", MODES)
def test_a_lead_saved_as_ten_digits_still_blocks(mode):
    db = _db(mode)
    db.add("leads", tenant_id=TENANT, phone="9876543210", opted_out=True)
    res, send = _send(db, mode)
    assert res.status_code == 409
    send.assert_not_awaited()


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("indian_lead", ["+916591234567", "916591234567", "6591234567"])
def test_an_overseas_number_never_matches_an_indian_lead(mode, indian_lead):
    """+65 9123 4567 and the Indian 65912 34567 share digits but are two people."""
    db = _db(mode)
    db.add("leads", tenant_id=TENANT, phone=indian_lead, opted_out=True)
    res, send = _send(db, mode, phone="+6591234567")
    assert res.status_code == 200
    send.assert_awaited_once()


@pytest.mark.parametrize("mode", MODES)
def test_a_failed_said_stop_lookup_still_sends(mode):
    """A database hiccup must not stop the client's whole campaign: the send goes, as before."""
    from unittest.mock import patch
    db = _db(mode)
    with patch("app.services.said_stop._spellings", side_effect=RuntimeError("db down")):
        res, send = _send(db, mode)
    assert res.status_code == 200
    send.assert_awaited_once()


@pytest.mark.parametrize("mode", MODES)
def test_said_stop_in_another_business_does_not_block(mode):
    db = _db(mode)
    db.add("leads", tenant_id=OTHER, phone=PHONE, opted_out=True)
    res, send = _send(db, mode)
    assert res.status_code == 200
    send.assert_awaited_once()


@pytest.mark.parametrize("mode", MODES)
def test_a_lead_who_did_not_say_stop_still_gets_marketing(mode):
    db = _db(mode)
    db.add("leads", tenant_id=TENANT, phone=PHONE, opted_out=False)
    res, send = _send(db, mode)
    assert res.status_code == 200
    send.assert_awaited_once()
