"""WhatsApp shop, step 1 (Task 7): cash on delivery confirm, cancel and the 2-hour timeout."""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from app.services import shop_catalog, shop_cod
from tests.shop_fixture import T1, add_item, make_db

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
PHONE = "+919000000001"
TPL = {"id": "tp1", "name": "anril_cod_confirm", "language": "en", "status": "APPROVED"}


def _iso(dt):
    return dt.isoformat()


def _db(inbound=NOW - timedelta(hours=1)):
    db = make_db()
    lead = db.rows("leads")[0]
    lead["last_inbound_at"] = _iso(inbound) if inbound else None
    return db


def _deal(db, did="d1", *, confirmed=None, confirm_by=NOW + timedelta(hours=1), stage="awaiting_payment",
          payment="cod", qty=1, item="I1"):
    d = {"id": did, "tenant_id": T1, "lead_id": "L1", "stage": stage, "shop_payment": payment,
         "cod_confirmed_at": confirmed, "cod_confirm_by": _iso(confirm_by) if confirm_by else None,
         "deal_number": 42, "total_paise": 109900, "bill_token": "bt_1", "delivery_status": "working"}
    db.rows("deals").append(d)
    db.rows("deal_items").append({"deal_id": did, "catalog_item_id": item, "variant_id": None, "qty": qty, "name": "Saree"})
    return d


def _senders():
    return (patch("app.services.meta_cloud.send_interactive_buttons", new=AsyncMock(return_value={"messages": [{"id": "w1"}]})),
            patch("app.services.meta_cloud.send_cta_url_message", new=AsyncMock(return_value={"messages": [{"id": "w2"}]})),
            patch("app.services.meta_cloud.send_template_message", new=AsyncMock(return_value={"messages": [{"id": "w3"}]})))


@pytest.mark.asyncio
async def test_ask_confirm_in_window_sends_buttons():
    db = _db(); d = _deal(db)
    b, c, t = _senders()
    with b as sb, c, t as st:
        out = await shop_cod.ask_confirm(db, T1, d, PHONE, now=NOW)
    assert out == "buttons"
    body = sb.await_args.args[1]
    assert body == "Confirm your cash on delivery order D-0042, ₹1,099?"
    assert [x["id"] for x in sb.await_args.args[2]] == ["cod_yes:d1", "cod_no:d1"]
    st.assert_not_awaited()
    assert any(m["direction"] == "outbound" for m in db.rows("messages"))


@pytest.mark.asyncio
async def test_cod_outside_window_with_template():
    db = _db(inbound=NOW - timedelta(days=3)); d = _deal(db)
    b, c, t = _senders()
    with b as sb, c, t as st, patch("app.services.call_details_share._approved_templates", return_value=[TPL]):
        out = await shop_cod.ask_confirm(db, T1, d, PHONE, now=NOW)
    assert out == "template"
    sb.assert_not_awaited()
    assert st.await_args.args[1] == "anril_cod_confirm"
    params = [p["text"] for p in st.await_args.kwargs["components"][0]["parameters"]]
    assert params == ["Ann Lee", "D-0042", "₹1,099"]


@pytest.mark.asyncio
async def test_cod_outside_window_without_template_alerts_staff():
    db = _db(inbound=None); d = _deal(db)
    b, c, t = _senders()
    with b as sb, c, t as st, patch("app.services.call_details_share._approved_templates", return_value=[]), \
         patch("app.services.alert_events.shop_order_alert", return_value=1) as alert:
        out = await shop_cod.ask_confirm(db, T1, d, PHONE, now=NOW)
    assert out == "staff_alerted"
    sb.assert_not_awaited(); st.assert_not_awaited()
    kw = alert.call_args.kwargs
    assert kw["title"] == "Call to confirm a COD order"
    assert kw["text"] == "Call Ann Lee to confirm COD order D-0042."


@pytest.mark.asyncio
async def test_yes_confirms_once():
    db = _db(); _deal(db)
    b, c, t = _senders()
    with b, c as sc, t:
        assert await shop_cod.handle_button(db, T1, PHONE, "cod_yes:d1", now=NOW) is True
        assert db.rows("deals")[0]["cod_confirmed_at"]
        assert sc.await_count == 1
        assert sc.await_args.kwargs["body_text"] == "Order D-0042 confirmed. We'll send it soon."
        assert sc.await_args.kwargs["button_text"] == "View order"
        assert sc.await_args.kwargs["button_url"].endswith("/bill/bt_1")
        assert await shop_cod.handle_button(db, T1, PHONE, "cod_yes:d1", now=NOW) is True
        assert sc.await_count == 1


@pytest.mark.asyncio
async def test_yes_from_other_phone_ignored():
    db = _db(); _deal(db)
    b, c, t = _senders()
    with b, c as sc, t:
        assert await shop_cod.handle_button(db, T1, "+919111111111", "cod_yes:d1", now=NOW) is False
    assert not db.rows("deals")[0]["cod_confirmed_at"]
    sc.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_cancels():
    db = _db(); _deal(db)
    b, c, t = _senders()
    with b, c, t, patch("app.services.deals.mark_lost") as lost, \
         patch("app.services.ai_reply.send_whatsapp", new=AsyncMock(return_value="w9")) as sw:
        assert await shop_cod.handle_button(db, T1, PHONE, "cod_no:d1", now=NOW) is True
    assert lost.call_args.args[:3] == (T1, "d1", "Customer cancelled COD")
    assert sw.await_args.args[1] == "Order D-0042 is cancelled."


@pytest.mark.asyncio
async def test_timeout_cancels_only_unconfirmed_and_overdue():
    db = _db()
    _deal(db, "over", confirm_by=NOW - timedelta(minutes=1))
    _deal(db, "fresh", confirm_by=NOW + timedelta(minutes=30))
    _deal(db, "done", confirmed=_iso(NOW), confirm_by=NOW - timedelta(hours=1))
    _deal(db, "online", payment="online", confirm_by=NOW - timedelta(hours=1))
    b, c, t = _senders()
    with b, c as sc, t, patch("app.services.deals.mark_lost") as lost, \
         patch("app.services.shop_links.issue_token", return_value="tok"):
        n = await shop_cod.cancel_unconfirmed(now=NOW, db=db)
    assert n == 1
    assert lost.call_args.args[:3] == (T1, "over", "COD not confirmed in 2 hours")
    assert sc.await_args.kwargs["body_text"] == "We didn't hear back, so order D-0042 is cancelled. Tap below to order again."
    assert sc.await_args.kwargs["button_text"] == "Open shop"


def test_confirmed_cod_holds_stock_in_shop():
    db = _db(); add_item(db, "I1", stock=1)
    _deal(db, confirmed=_iso(NOW))
    assert shop_catalog.available(db, T1, "I1", None) == 0


@pytest.mark.asyncio
async def test_confirm_after_job_claim_is_refused():
    db = _db(); _deal(db, confirm_by=NOW - timedelta(minutes=1))
    b, c, t = _senders()
    with b, c as sc, t, patch("app.services.shop_links.issue_token", return_value="tok"):
        with patch("app.services.deals.mark_lost"):
            assert await shop_cod.cancel_unconfirmed(now=NOW, db=db) == 1
        sc.reset_mock()
        assert await shop_cod.handle_button(db, T1, PHONE, "cod_yes:d1", now=NOW) is True
    assert not db.rows("deals")[0]["cod_confirmed_at"]
    assert sc.await_args.kwargs["body_text"] == "Order D-0042 is already cancelled. Tap below to order again."
    assert sc.await_args.kwargs["button_text"] == "Open shop"


@pytest.mark.asyncio
async def test_job_skips_order_confirmed_after_select():
    db = _db(); _deal(db, confirm_by=NOW - timedelta(minutes=1))
    orig = db.table

    class Proxy:
        def __init__(self, q): self._q = q
        def __getattr__(self, n):
            a = getattr(self._q, n)
            if not callable(a): return a
            def call(*x, **k):
                r = a(*x, **k)
                return self if r is self._q else r
            return call
        def execute(self):
            r = self._q.execute()
            db.rows("deals")[0]["cod_confirmed_at"] = _iso(NOW)   # customer taps Confirm now
            return r

    first = {"done": False}
    def table(name):
        q = orig(name)
        if name == "deals" and not first["done"]:
            first["done"] = True
            return Proxy(q)
        return q
    db.table = table
    b, c, t = _senders()
    with b, c as sc, t, patch("app.services.deals.mark_lost") as lost:
        assert await shop_cod.cancel_unconfirmed(now=NOW, db=db) == 0
    lost.assert_not_called(); sc.assert_not_awaited()


@pytest.mark.asyncio
async def test_won_deal_survives_cancel_tap():
    db = _db(); _deal(db, stage="won")
    b, c, t = _senders()
    with b, c, t, patch("app.services.ai_reply.send_whatsapp", new=AsyncMock(return_value="w9")) as sw:
        assert await shop_cod.handle_button(db, T1, PHONE, "cod_no:d1", now=NOW) is True
    assert db.rows("deals")[0]["stage"] == "won"
    sw.assert_not_awaited()
