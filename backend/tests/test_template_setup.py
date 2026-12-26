"""Templates > Set up templates (plan board 18 Dec 2026, phases 2-3): one list of Anril's own templates, a checklist
driven by the switched-on features, edits that keep every blank, and a submit where one template's problem never
stops the others."""
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from app.services import template_setup as ts
from app.services.template_rules import body_problems
from tests.fake_supabase import FakeSupabase

T = "tenant-1"
OFF = {f: False for f in ts.FEATURE_LABELS}


def _db(*rows):
    db = FakeSupabase()
    for r in rows:
        db.rows("message_templates").append({"tenant_id": T, "meta_waba_id": None, **r})
    return db


def _overview(db, **on):
    with patch.object(ts, "features_on", return_value={**OFF, **on}), \
         patch("app.config_dynamic.get_setting", return_value=None):
        return ts.overview(db, T)


# ── The list ──

def test_every_template_has_a_label_and_an_example_for_each_blank():
    for e in ts.entries():
        blanks = set(ts._VAR.findall(e.spec["body"]))
        assert len(blanks) == len(e.labels) == len(e.spec["examples"]), e.key
        if not e.extra.get("fixed"):  # WhatsApp writes a fixed one (the login code), starting on the code
            assert body_problems(e.spec["body"]) == [], e.key
        assert e.group in {g for g, _, _ in ts.GROUPS} and e.feature in ts.FEATURE_LABELS, e.key
    assert len({e.key for e in ts.entries()}) == len({e.name for e in ts.entries()}) == len(ts.entries())


def test_the_list_uses_the_senders_own_wording():
    from app.services import booking_messages, orders
    assert ts.entry("order_bill").spec is orders.ORDER_TEMPLATES["bill"]
    assert ts.entry("booking_update").spec is booking_messages.BOOKING_TEMPLATES["update"]


# ── The checklist ──

def test_checklist_shows_only_switched_on_features_and_counts_what_is_left():
    db = _db({"name": "anril_booking_reminder", "status": "PENDING"})
    out = _overview(db, bookings=True)
    assert [c["feature"] for c in out["checklist"]] == ["bookings"]
    statuses = {t["key"]: t["status"] for t in out["checklist"][0]["templates"]}
    assert statuses == {"booking_update": "MISSING", "booking_reminder": "PENDING", "booking_ticket": "MISSING",
                        "advance_due": "MISSING", "advance_due_pay": "MISSING"}
    assert out["todo"] == 1  # the update; the reminder waits for Meta, the e-ticket and Pay now are optional
    assert "Cash on delivery" in out["off"] and "Bookings" not in out["off"]


def test_a_rejected_template_is_still_to_do_and_shows_why():
    db = _db({"name": "anril_order_update", "status": "REJECTED", "rejection_reason": "Too promotional"})
    out = _overview(db, orders=True)
    item = next(i for i in out["templates"] if i["key"] == "order_update")
    assert (item["status"], item["needed"], item["rejection_reason"]) == ("REJECTED", True, "Too promotional")


def test_handover_alerts_need_the_ready_made_template_only_when_none_is_picked():
    db = _db()
    assert next(i for i in _overview(db, escalation=True)["templates"] if i["key"] == "staff_handover")["needed"]
    db.rows("message_templates").append({"id": "tp1", "tenant_id": T, "name": "my_alert", "status": "APPROVED"})
    cfg = {"whatsapp_escalation_notifications": {"enabled": True, "template_id": "tp1"}}
    with patch("app.services.notification_config.get_notification_config", return_value=cfg):
        item = next(i for i in _overview(db, escalation=True)["templates"] if i["key"] == "staff_handover")
    assert (item["status"], item["picked"]) == ("APPROVED", "my_alert")


def test_a_feature_check_that_fails_reads_as_off():
    assert ts._safe(lambda: 1 / 0) is False


# ── Edits ──

def test_the_owner_may_change_the_words_but_not_the_blanks():
    e = ts.entry("booking_update")
    ok = ts.check_edits(e, "Hello {{1}}! Your {{2}} booking with {{4}} is on {{3}}. Code {{5}}.", None, None)
    assert ok["body"].startswith("Hello {{1}}!")
    for bad in ("Hello {{1}}, your booking is on {{3}}. Code {{5}}.",            # a blank removed
                "Hello {{1}} {{6}}, {{2}} with {{4}} on {{3}}. Code {{5}}.",     # a blank added
                "Hello {{1}}, {{2}} with {{4}} on {{3}}. Code {{5}}"):           # ends on a blank
        with pytest.raises(ts.SetupError):
            ts.check_edits(e, bad, None, None)


@pytest.mark.parametrize("header,footer", [
    ({"type": "TEXT", "text": "x" * 61}, None),
    ({"type": "TEXT", "text": "Hi {{1}}"}, None),
    ({"type": "IMAGE", "source": "fixed"}, None),                  # no sample uploaded
    ({"type": "DOCUMENT", "source": "anril", "sample_handle": "h"}, None),  # Anril makes only bills
    (None, "Thanks {{1}}"),
    (None, "y" * 61),
])
def test_header_and_footer_follow_whatsapps_limits(header, footer):
    with pytest.raises(ts.SetupError):
        ts.check_edits(ts.entry("order_update"), None, header, footer)


def test_a_bill_pdf_always_carries_the_invoice_anril_makes():
    v = ts.check_edits(ts.entry("bill_pdf"), None, {"type": "NONE"}, None)
    assert (v["header_type"], v["source"]) == ("DOCUMENT", "anril")


# ── Submit ──

@pytest.mark.asyncio
async def test_one_bad_template_never_stops_the_others():
    db = _db()
    made = AsyncMock(return_value={})
    with patch("app.routes.templates.create_template_record", made), \
         patch.object(ts, "features_on", return_value=OFF), patch("app.config_dynamic.get_setting", return_value=None):
        out = await ts.submit(db, T, [{"key": "order_update", "body": "Hi {{1}}, {{2}} is ready."},
                                      {"key": "booking_update"}, {"key": "nope"}])
    by_key = {r["key"]: r for r in out["results"]}
    assert not by_key["order_update"]["ok"] and "blank" in by_key["order_update"]["problem"]
    assert by_key["booking_update"]["ok"] and not by_key["nope"]["ok"]
    assert [c.args[0].name for c in made.await_args_list] == ["anril_booking_update"]


@pytest.mark.asyncio
async def test_meta_saying_no_is_shown_next_to_that_template():
    made = AsyncMock(side_effect=HTTPException(status_code=400, detail="Meta said no"))
    with patch("app.routes.templates.create_template_record", made), \
         patch.object(ts, "features_on", return_value=OFF), patch("app.config_dynamic.get_setting", return_value=None):
        out = await ts.submit(_db(), T, [{"key": "form_lead_hello"}])
    assert out["results"] == [{"key": "form_lead_hello", "ok": False, "problem": "Meta said no"}]


@pytest.mark.asyncio
async def test_a_rejected_template_is_edited_under_its_own_name_and_an_approved_one_is_left_alone():
    db = _db({"id": "r1", "name": "anril_order_update", "status": "REJECTED"},
             {"id": "a1", "name": "anril_order_bill", "status": "APPROVED"})
    made, edited = AsyncMock(return_value={}), AsyncMock(return_value={})
    with patch("app.routes.templates.create_template_record", made), \
         patch("app.routes.templates.update_template_record", edited), \
         patch.object(ts, "features_on", return_value=OFF), patch("app.config_dynamic.get_setting", return_value=None):
        out = await ts.submit(db, T, [{"key": "order_update"}, {"key": "order_bill"}])
    assert all(r["ok"] for r in out["results"])
    made.assert_not_awaited()
    assert edited.await_args.args[0] == "r1"


@pytest.mark.asyncio
async def test_each_customers_own_file_is_remembered_on_the_template():
    db = _db()

    async def create(payload, tenant_id, *, header_source="fixed"):  # the source goes in with the row
        db.rows("message_templates").append({"tenant_id": T, "name": payload.name, "status": "PENDING",
                                             "header_media_type": payload.header_media_type,
                                             "header_source": header_source})
        return {}
    with patch("app.routes.templates.create_template_record", create), \
         patch.object(ts, "features_on", return_value=OFF), patch("app.config_dynamic.get_setting", return_value=None):
        out = await ts.submit(db, T, [{"key": "booking_update",
                                       "header": {"type": "DOCUMENT", "source": "record", "sample_handle": "4::h"}}])
    assert out["results"][0]["ok"]
    row = next(r for r in db.rows("message_templates") if r["name"] == "anril_booking_update")
    assert (row["header_media_type"], row["header_source"]) == ("DOCUMENT", "record")


# ── Handover alerts fall back to the ready-made template ──

def test_handover_alerts_use_the_ready_made_template_when_none_is_picked():
    from app.services.whatsapp_notify import escalation_template_id
    db = _db({"id": "rm1", "name": "anril_staff_handover", "status": "APPROVED"})
    assert escalation_template_id(db, T, {"template_id": "mine"}) == "mine"
    assert escalation_template_id(db, T, {}) == "rm1"
    assert escalation_template_id(_db({"id": "x", "name": "anril_staff_handover", "status": "PENDING"}), T, {}) is None


def test_the_setup_page_routes_are_mounted():
    from fastapi.testclient import TestClient
    from app.dependencies.auth import get_current_user
    from app.dependencies.tenant import get_tenant_and_role, get_tenant_id
    from app.main import app
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1"}
    app.dependency_overrides[get_tenant_id] = lambda: T
    app.dependency_overrides[get_tenant_and_role] = lambda: {"tenant_id": T, "role": "owner", "user_id": "u1", "permissions": []}
    try:
        with patch("app.routes.template_setup.get_supabase", return_value=_db()), \
             patch.object(ts, "features_on", return_value={**OFF, "orders": True}), \
             patch("app.config_dynamic.get_setting", return_value=None):
            res = TestClient(app).get("/api/v1/templates/setup")
        assert res.status_code == 200, res.text
        assert res.json()["checklist"][0]["feature"] == "orders"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_the_e_ticket_submits_with_a_sample_anril_makes():
    """Code review 18 Dec: its header is locked, so the page sends no header and no sample; it must still go."""
    db = _db()
    made = []

    async def create(payload, tenant_id, *, header_source="fixed"):
        made.append((payload.name, payload.header_media_type, payload.header_media_url, header_source))
        return {}
    with patch("app.routes.templates.create_template_record", create), \
         patch.object(ts, "_made_up_sample", AsyncMock(return_value="4::ticket")), \
         patch.object(ts, "features_on", return_value=OFF), patch("app.config_dynamic.get_setting", return_value=None):
        out = await ts.submit(db, T, [{"key": "booking_ticket"}])
    assert out["results"][0]["ok"], out["results"]
    assert made == [("anril_booking_ticket", "DOCUMENT", "4::ticket", "record")]
    view = next(t for t in out["templates"] if t["key"] == "booking_ticket")
    assert view["header"]["source"] == "record" and view["header"]["locked"]


@pytest.mark.asyncio
async def test_a_rejected_templates_file_choice_is_saved_before_the_edit_goes():
    db = _db({"id": "r1", "name": "anril_booking_update", "status": "REJECTED", "header_source": "fixed"})
    seen = []

    async def update(template_id, payload, tenant_id):
        seen.append(db.rows("message_templates")[0]["header_source"])
        return {}
    with patch("app.routes.templates.update_template_record", update), \
         patch.object(ts, "features_on", return_value=OFF), patch("app.config_dynamic.get_setting", return_value=None):
        await ts.submit(db, T, [{"key": "booking_update",
                                 "header": {"type": "DOCUMENT", "source": "record", "sample_handle": "4::h"}}])
    assert seen == ["record"]


def test_the_send_template_box_leaves_out_per_customer_templates_but_order_senders_see_them():
    from app.services.call_details_share import _approved_templates
    link = "https://x.supabase.co/storage/v1/object/public/template-media/t/s.pdf"
    db = _db({"id": "a", "name": "a", "status": "APPROVED", "meta_waba_id": "w", "header_media_type": "DOCUMENT",
              "header_media_url": link, "header_source": "fixed"},
             {"id": "b", "name": "b", "status": "APPROVED", "meta_waba_id": "w", "header_media_type": "DOCUMENT",
              "header_media_url": link, "header_source": "record"})
    with patch("app.services.call_details_share.get_setting", return_value="w"), \
         patch("app.services.call_details_share.is_ours", return_value=True):
        assert [t["id"] for t in _approved_templates(db, T, with_media=True)] == ["a"]
        assert [t["id"] for t in _approved_templates(db, T, with_media=True, own_files=True)] == ["a", "b"]


@pytest.mark.asyncio
async def test_the_made_up_sample_is_a_real_pdf():
    from app.services.catalog_files import sniff
    up = AsyncMock(return_value="4::h")
    with patch("app.routes.templates._meta_app_id", return_value="app"), \
         patch("app.services.meta_cloud.upload_media_for_template", up), \
         patch("app.services.template_media.save_upload") as saved:
        assert await ts._made_up_sample(FakeSupabase(), T, ts.entry("booking_ticket")) == "4::h"
    data = up.await_args.kwargs["file_bytes"]
    assert sniff(data) == ("document", "application/pdf") and saved.called


def test_every_ready_made_wording_ends_with_words_not_a_blank():
    """The Set up page refuses a body whose last blank is followed only by a dot (templateSetupApi.draftProblem),
    so a ready-made one ending "Code {{5}}." blocked the whole Send button (browser check, 18 Dec 2026)."""
    import re
    ending = [e.key for e in ts.entries() if re.search(r"\{\{\d+\}\}[.\s]*$", e.spec.get("body") or "")]
    assert ending == []


# ── The login code (OTP): WhatsApp writes the words, Anril only sends it for approval ──

def test_otp_item_is_in_login_codes_and_needed_once_otp_is_used():
    item = next(i for i in _overview(_db(), otp=True)["templates"] if i["key"] == "otp_code")
    assert item["group"] == "codes" and item["name"] == "anril_otp_code" and item["category"] == "AUTHENTICATION"
    assert item["fixed"] is True and item["needed"] is True and item["status"] == "MISSING"
    assert "verification code" in item["body"]
    off = next(i for i in _overview(_db())["templates"] if i["key"] == "otp_code")
    assert off["needed"] is False
    assert {"key": "codes", "title": "Login codes"}.items() <= next(
        g for g in _overview(_db())["groups"] if g["key"] == "codes").items()


def test_otp_item_reads_as_picked_when_another_otp_template_is_chosen():
    db = _db()
    db.rows("otp_settings").append({"tenant_id": T, "wa_template_name": "my_code", "wa_template_language": "en"})
    db.rows("otp_settings").append({"tenant_id": "other", "wa_template_name": "theirs", "wa_template_language": "en"})
    out = _overview(db, otp=True)
    item = next(i for i in out["templates"] if i["key"] == "otp_code")
    assert item["picked"] == "my_code" and item["status"] == "APPROVED"
    assert all(i["key"] != "otp_code" for i in out["templates"] if i["needed"] and i["status"] not in ts.DONE)


@pytest.mark.asyncio
async def test_submitting_otp_sends_the_authentication_template_and_ignores_edits():
    db = _db()
    auth = AsyncMock()
    made = AsyncMock(return_value={})
    with patch("app.services.otp.submit_auth_template", auth), \
         patch("app.routes.templates.create_template_record", made), \
         patch.object(ts, "features_on", return_value=OFF), patch("app.config_dynamic.get_setting", return_value=None):
        out = await ts.submit(db, T, [{"key": "otp_code", "body": "Your code {{1}} is here, thanks"}])
    assert out["results"] == [{"key": "otp_code", "ok": True, "status": "PENDING"}]
    auth.assert_awaited_once_with(db, T)
    made.assert_not_awaited()


@pytest.mark.asyncio
async def test_whatsapp_refusing_the_login_code_is_shown_in_its_words():
    from app.services.otp import OtpError
    auth = AsyncMock(side_effect=OtpError(400, "template_rejected", "Name already used"))
    with patch("app.services.otp.submit_auth_template", auth), \
         patch.object(ts, "features_on", return_value=OFF), patch("app.config_dynamic.get_setting", return_value=None):
        out = await ts.submit(_db(), T, [{"key": "otp_code"}])
    assert out["results"] == [{"key": "otp_code", "ok": False, "problem": "Name already used"}]
