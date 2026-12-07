"""v9.2 wave 6 P116: evening summary v2 template, used only where v2 is APPROVED."""
import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_supabase import FakeSupabase  # noqa: E402

from app.services import evening_summary as ev  # noqa: E402

T = "t1"
NOW = datetime(2026, 11, 23, 14, 30, tzinfo=timezone.utc)          # 8 PM IST
OK = {"messages": [{"id": "wamid.1"}]}
ALL = {"orders": True, "calls": True, "ads": True, "bookings": True, "stock": True, "reach": True}
NONE = {k: False for k in ALL}


def _db(v2=None, old=None) -> FakeSupabase:
    db = FakeSupabase()
    db.add("tenants", id=T, name="Sri Stores", contact_phone="98765 43210")
    for name, status in ((ev.TEMPLATE_NAME_V2, v2), (ev.TEMPLATE_NAME, old)):
        if status:
            db.add("message_templates", tenant_id=T, name=name, status=status, meta_waba_id="w1", language="en",
                   body_text="x")
    return db


def _send(db):
    sender = AsyncMock(return_value=OK)
    with patch("app.services.call_details_share.get_setting", return_value="w1"), \
            patch("app.services.meta_cloud.send_template_message", sender), \
            patch.object(ev, "sender_for", return_value=None):
        sent = ev.send_one(db, T, {"on": True}, NOW)
    return sent, sender


def _texts(sender) -> list[str]:
    comps = sender.call_args.kwargs["components"]
    return [p["text"] for c in comps for p in c["parameters"]]


def test_old_used_until_v2_approved():
    for v2 in ("PENDING", "REJECTED", None):
        sent, sender = _send(_db(v2=v2, old="APPROVED"))
        assert sent and sender.call_args.args[1] == ev.TEMPLATE_NAME
        assert len(_texts(sender)) == 5 and _texts(sender)[0] == "Sri Stores"
        assert _texts(sender)[4] in ("No payments today.",) or _texts(sender)[4].startswith("Money in today")


def test_v2_used_when_approved():
    sent, sender = _send(_db(v2="APPROVED", old="APPROVED"))
    assert sent and sender.call_args.args[1] == ev.TEMPLATE_NAME_V2
    comps = sender.call_args.kwargs["components"]
    assert [c["type"] for c in comps] == ["body"]          # static button URLs: no button parameters
    assert len(_texts(sender)) == 5
    sent, sender = _send(_db(v2="APPROVED", old=None))
    assert sent and sender.call_args.args[1] == ev.TEMPLATE_NAME_V2


def test_no_template_no_send():
    for v2, old in ((None, None), ("PENDING", "PENDING"), ("REJECTED", None)):
        sent, sender = _send(_db(v2=v2, old=old))
        assert sent is False and sender.call_count == 0


def test_values_clean():
    summary = {"chats": 1, "new_leads": 0, "orders": 2, "money_paise": 0, "calls": 0, "stock_low": 1,
               "reach_sent": 0, "ad_spend_paise": 0, "bookings_tomorrow": 0, "drawer_difference_paise": 0}
    v = ev.v2_values("Sri\nStores\t  Main     Road", summary, ALL)
    assert len(v) == 5 and v[0] == "Sri Stores Main Road"
    long = ev.v2_values("S", {}, NONE)
    for vals in (v, long, ev.v2_values("", {}, ALL)):
        for x in vals:
            assert x and "\n" not in x and "\t" not in x and "    " not in x and len(x) <= 200
    big = ev.v2_values("S" * 500, summary, ALL)
    assert all(len(x) <= 200 for x in big)
    assert ev._clean("a" * 300).endswith("…") and len(ev._clean("a" * 300)) == 200
    assert ev.TEMPLATE_BODY_V2.count("{{") == 5 and "\n" in ev.TEMPLATE_BODY_V2


def test_only_modules_in_use():
    summary = {"chats": 3, "new_leads": 1, "orders": 5, "money_paise": 12_450_00, "calls": 9, "stock_low": 2,
               "reach_sent": 4, "ad_spend_paise": 500_00, "bookings_tomorrow": 3, "drawer_difference_paise": 0}
    v = ev.v2_values("Sri Stores", summary, NONE)
    assert v[3] == "Nothing else to report" and v[4] == "Open Anril to plan it"
    assert v[2] == "₹12,450 in. Cash drawer matched" and v[1] == "3 chats, 1 new customer"
    v = ev.v2_values("Sri Stores", summary, {**NONE, "stock": True, "ads": True, "bookings": True})
    assert v[3] == "2 items low on stock · ₹500 on ads" and "order" not in v[3] and "call" not in v[3]
    assert v[4] == "3 bookings"
    v = ev.v2_values("S", summary, ALL)
    assert v[3] == "5 orders · 2 items low on stock · 4 messages sent to customers · 9 calls · ₹500 on ads"


def test_money_line_and_drawer():
    s = {"money_paise": 0}
    assert ev.v2_values("S", s, NONE)[2] == "No payments today"
    s = {"money_paise": 100_00, "drawer_difference_paise": -50_00}
    assert ev.v2_values("S", s, NONE)[2] == "₹100 in. Cash ₹50 short"
    s = {"money_paise": 100_00, "drawer_difference_paise": 20_00}
    assert ev.v2_values("S", s, NONE)[2] == "₹100 in. Cash ₹20 over"
    assert ev.v2_values("S", {"money_paise": 100_00}, NONE)[2] == "₹100 in"       # day not closed: no drawer text
    assert ev.v2_values("S", {"bookings_tomorrow": 0}, {**NONE, "bookings": True})[4] == "Nothing booked yet"


def test_build_extras_reads_today_and_tomorrow():
    db = _db()
    today, yday = "2026-11-23T05:00:00+00:00", "2026-11-22T05:00:00+00:00"
    db.add("call_logs", tenant_id=T, created_at=today)
    db.add("call_logs", tenant_id=T, created_at=yday)
    db.add("bookings", tenant_id=T, status="booked", booking_date="2026-11-24")
    db.add("bookings", tenant_id=T, status="cancelled", booking_date="2026-11-24")
    db.add("day_closings", tenant_id=T, day="2026-11-23", difference_paise=-100)
    x = ev.build_extras(db, T, NOW)
    assert x["calls"] == 1 and x["bookings_tomorrow"] == 1 and x["drawer_difference_paise"] == -100


def test_submit_submits_v2_once():
    db = _db()
    created = []

    async def fake_create(payload, tenant_id):
        created.append(payload)
        db.add("message_templates", tenant_id=tenant_id, name=payload.name, status="PENDING", meta_waba_id="w1",
               language="en", body_text=payload.body_text)

    with patch("app.routes.templates.create_template_record", fake_create):
        first = asyncio.run(ev.submit_template(db, T))
        again = asyncio.run(ev.submit_template(db, T))
    assert [p.name for p in created] == [ev.TEMPLATE_NAME, ev.TEMPLATE_NAME_V2]
    v2 = created[1]
    assert v2.category == "UTILITY" and v2.body_text == ev.TEMPLATE_BODY_V2
    assert [b.text for b in v2.buttons] == ["Open Home", "See money", "Open stock"]
    assert all(b.type == "URL" and b.url.startswith("https://") for b in v2.buttons)
    assert v2.buttons[2].url.endswith("/dashboard/catalog")   # the Items tab shows stock; there is no stock tab
    assert first["v2_status"] == "PENDING" and again["v2_status"] == "PENDING" and not again["problems"]
    assert len(db.tables["message_templates"]) == 2


def test_submit_resubmits_rejected_v2_only():
    db = _db(v2="REJECTED", old="APPROVED")
    created = []

    async def fake_create(payload, tenant_id):
        created.append(payload.name)

    with patch("app.routes.templates.create_template_record", fake_create):
        asyncio.run(ev.submit_template(db, T))
    assert created == [ev.TEMPLATE_NAME_V2]


def test_settings_carry_v2_status():
    assert ev.get_settings(_db(v2="PENDING"), T)["v2_status"] == "PENDING"
    assert ev.get_settings(_db(), T)["v2_status"] is None


def test_recipient_is_owner_only():
    db = _db(v2="APPROVED")
    sent, sender = _send(db)
    assert sent
    assert sender.call_args.args[0] == ev.owner_phone(db, T)
    assert sender.call_args.kwargs["skip_blocked_check"] is True
    assert sender.call_count == 1
    # no owner number: nothing goes anywhere
    db2 = FakeSupabase()
    db2.add("tenants", id=T, name="Sri Stores")
    db2.add("message_templates", tenant_id=T, name=ev.TEMPLATE_NAME_V2, status="APPROVED", meta_waba_id="w1",
            language="en", body_text="x")
    sent, sender = _send(db2)
    assert sent is False and sender.call_count == 0


def test_unread_part_is_left_out_not_shown_as_zero():
    summary = {"chats": 1, "new_leads": 0, "orders": 2, "money_paise": 0, "stock_low": 0}   # calls/ads/reach/bookings unread
    v = ev.v2_values("S", summary, ALL)
    assert v[3] == "2 orders · 0 items low on stock"          # a real 0 stays; unread parts vanish
    assert v[4] == "Open Anril to plan it"
    assert "call" not in v[3] and "ads" not in v[3] and "messages" not in v[3]


class _Broken:
    """A database where some tables cannot be read: every query on them raises."""
    def __init__(self, db, broken):
        self._db, self._broken = db, set(broken)

    def table(self, name):
        if name in self._broken:
            raise RuntimeError(f"{name} is down")
        return self._db.table(name)

    def __getattr__(self, name):
        return getattr(self._db, name)


def test_v2_unread_chats_and_money_say_not_available_through_build_summary():
    db = _Broken(_db(v2="APPROVED"), ["messages", "deal_payments", "deals"])
    summary = ev.build_summary(db, T, NOW, unread=None)
    assert summary["chats"] is None and summary["money_paise"] is None and summary["orders"] is None
    assert summary["new_leads"] == 0                       # a real read of 0 stays 0
    v = ev.v2_values("S", summary, ALL)
    assert v[1] == "0 new customers (chat count not available)"
    assert v[2] == "not available"                         # never "No payments today" for an unread day
    assert "order" not in v[3]                             # left out, never "0 orders"


def test_v2_chat_line_when_only_new_customers_unread_or_both():
    assert ev.v2_values("S", {"chats": 3, "new_leads": None}, NONE)[1] == "3 chats"
    assert ev.v2_values("S", {"chats": None, "new_leads": None}, NONE)[1] == "not available"
    assert ev.v2_values("S", {"money_paise": None, "drawer_difference_paise": 0}, NONE)[2] == "not available. Cash drawer matched"


def test_old_template_keeps_zero_for_an_unread_part():
    db = _Broken(_db(old="APPROVED"), ["messages", "deal_payments"])
    summary = ev.build_summary(db, T, NOW)
    assert summary["chats"] == 0 and summary["money_paise"] == 0
    assert ev.template_values("S", summary)[1] == "0" and ev.template_values("S", summary)[4] == "No payments today."


def test_send_one_v2_never_prints_zero_for_unread_money():
    db = _Broken(_db(v2="APPROVED"), ["deal_payments"])
    sent, sender = _send(db)
    assert sent and sender.call_args.args[1] == ev.TEMPLATE_NAME_V2
    assert _texts(sender)[2] == "not available"


def _settings(db):
    with patch("app.services.call_details_share.get_setting", return_value="w1"):
        return ev.get_settings(db, T)


def test_settings_follow_what_will_actually_send():
    s = _settings(_db(v2="APPROVED"))
    assert s["sending"] == "new" and s["waiting_for_approval"] is False and s["note"] is None
    s = _settings(_db(v2="APPROVED", old="PENDING"))          # v2 approved: never "Waiting for WhatsApp to approve"
    assert s["sending"] == "new" and s["note"] is None
    s = _settings(_db(v2="PENDING", old="APPROVED"))
    assert s["sending"] == "old" and s["waiting_for_approval"] is False and s["note"] is None
    s = _settings(_db(v2="PENDING", old="PENDING"))
    assert s["sending"] is None and s["waiting_for_approval"] is True and s["note"] == "Waiting for WhatsApp to approve"
    s = _settings(_db())
    assert s["sending"] is None and s["note"] == "Waiting for WhatsApp to approve"
