"""WhatsApp shop COD, production fixes F5, F6 and F9 (live test on kelirsm, 2026-12-10):
- F5 one piece is never promised twice: confirming goes through the locked shop_cod_confirm (migration 390);
- F6 stock holds come from one database call (shop_cod_holds), never from reading every open COD order;
- F9 every COD order has its 2-hour clock from the moment it is made; cod_asked_at claims the WhatsApp ask."""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from app.services import shop_catalog, shop_cod
from tests.shop_fixture import T1, T2, add_item, make_db

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
PHONE = "+919000000001"


def _deal(db, did, *, number, tenant=T1, item="I1", qty=1, confirmed=None, lead="L1"):
    db.rows("deals").append({
        "id": did, "tenant_id": tenant, "lead_id": lead, "stage": "awaiting_payment", "shop_payment": "cod",
        "cod_confirmed_at": confirmed, "cod_confirm_by": (NOW + timedelta(hours=1)).isoformat(),
        "deal_number": number, "total_paise": 3100, "bill_token": f"bt_{did}", "delivery_status": "working"})
    db.rows("deal_items").append({"deal_id": did, "tenant_id": tenant, "catalog_item_id": item, "variant_id": None,
                                  "qty": qty, "name": "Saree"})


def _db():
    db = make_db()
    db.rows("leads")[0]["last_inbound_at"] = (NOW - timedelta(hours=1)).isoformat()
    return db


def _whatsapp_connected():
    """orders.notify sends only when the business has WhatsApp connected."""
    return patch("app.config_dynamic.get_setting",
                 side_effect=lambda key, *a, **k: "x" if str(key).startswith("meta_") else None)


def _senders():
    return (patch("app.services.meta_cloud.send_interactive_buttons", new=AsyncMock(return_value={"messages": [{"id": "w1"}]})),
            patch("app.services.meta_cloud.send_cta_url_message", new=AsyncMock(return_value={"messages": [{"id": "w2"}]})),
            patch("app.services.ai_reply.send_whatsapp", new=AsyncMock(return_value="w4")))


# ── F5: the last piece ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_last_piece_confirmed_once():
    db = _db()
    add_item(db, "I1", stock=1)
    _deal(db, "d1", number=42)
    _deal(db, "d2", number=43)
    b, c, t = _senders()
    # orders.notify checks the 24-hour WhatsApp window against the real clock, so it is set to NOW too:
    # without this the test only passed until 24 hours after the customer's last message.
    with b, c as url, t as text, _whatsapp_connected(), patch("app.services.orders._now", lambda: NOW), \
         patch("app.services.alert_events.shop_order_alert", return_value=1) as alert:
        assert await shop_cod.handle_button(db, T1, PHONE, "cod_yes:d1", now=NOW)
        assert await shop_cod.handle_button(db, T1, PHONE, "cod_yes:d2", now=NOW)
    d1, d2 = db.rows("deals")
    assert d1["cod_confirmed_at"] and not d2["cod_confirmed_at"]
    assert "Order D-0042 confirmed" in url.await_args_list[0].kwargs["body_text"]
    assert text.await_args.args[1] == "Sorry, Saree just sold out, so we can't confirm order D-0043. We'll call you."
    kw = alert.call_args.kwargs
    assert (kw["deal_id"], kw["title"]) == ("d2", "COD order D-0043 can't be confirmed")
    assert kw["text"] == "Saree sold out before Ann Lee confirmed. Call them to offer something else or cancel it."


def test_staff_confirm_refused_when_sold_out():
    db = _db()
    add_item(db, "I1", stock=1)
    _deal(db, "d1", number=42, confirmed=NOW.isoformat())
    _deal(db, "d2", number=43)
    assert shop_cod.staff_confirm(db, T1, "d2") == {"status": "short", "short": ["Saree"]}
    assert not db.rows("deals")[1]["cod_confirmed_at"]


def test_staff_confirm_with_stock_confirms():
    db = _db()
    add_item(db, "I1", stock=2)
    _deal(db, "d1", number=42, confirmed=NOW.isoformat())
    _deal(db, "d2", number=43)
    assert shop_cod.staff_confirm(db, T1, "d2")["status"] == "confirmed"
    assert db.rows("deals")[1]["cod_confirmed_at"]


def test_untracked_stock_always_confirms():
    db = _db()
    add_item(db, "I1", stock=None)
    _deal(db, "d1", number=42, confirmed=NOW.isoformat(), qty=50)
    _deal(db, "d2", number=43, qty=50)
    assert shop_cod.staff_confirm(db, T1, "d2")["status"] == "confirmed"


def test_another_business_holds_never_block_this_one():
    db = _db()
    add_item(db, "I1", stock=1)
    add_item(db, "I1-b", tenant=T2, stock=1)
    _deal(db, "x1", number=7, tenant=T2, item="I1", confirmed=NOW.isoformat())  # same item id, other business
    _deal(db, "d1", number=42)
    assert shop_cod.staff_confirm(db, T1, "d1")["status"] == "confirmed"
    assert shop_cod.staff_confirm(db, T2, "d1")["status"] == "not_open"   # T2 can't confirm T1's order


# ── F6: holds from one database call ───────────────────────────────────────────

def _no_deal_reads(db):
    real = db.table

    def table(name):
        if name == "deals":
            raise AssertionError("holds must come from shop_cod_holds, not by reading every open COD order")
        return real(name)
    db.table = table


def test_holds_come_from_one_database_call():
    db = _db()
    add_item(db, "I1", stock=5000)
    for n in range(1200):
        _deal(db, f"d{n}", number=n + 1, confirmed=NOW.isoformat())
    _deal(db, "open", number=9999)                      # not confirmed: holds nothing
    _no_deal_reads(db)
    assert shop_catalog.held_qty(db, T1, "I1", None) == 1200
    assert shop_catalog._holds(db, T1) == {("I1", None): 1200}
    assert shop_catalog.available(db, T1, "I1", None) == 3800
