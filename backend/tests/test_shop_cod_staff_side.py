"""WhatsApp shop COD, production fixes F1 + F2 (live test on kelirsm, 2026-12-10), staff and payment side:
- the system never nudges a COD customer to pay (no Remind on the row, Remind all skips them, the reminder
  kind is refused), but staff can still send a pay link on purpose (customer asks, or at the door);
- a pay link that expires on a COD order only clears the link: the order stays, the customer pays cash;
- a COD order paid by link counts as confirmed;
- a confirmed COD order is in To pack (it was missing: To pack wanted money paid)."""
import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from app.routes import intake
from app.routes.intake import _handle_deal_payment_event
from app.services import orders
from tests.fake_supabase import FakeSupabase
from tests.test_orders import OrdersFake, T, _open

NOW = datetime.now(timezone.utc)


def _cod(**extra):
    return {"id": "c1", "tenant_id": T, "stage": "awaiting_payment", "shop_payment": "cod", "total_paise": 3100,
            "paid_paise": 0, "handover": "courier", "delivery_status": "working", "cod_confirmed_at": None,
            "cod_confirm_by": (NOW + timedelta(hours=2)).isoformat(), **extra}


# ── F1: no automatic nudges, links on purpose ─────────────────────────────────

def test_cod_order_row_offers_no_remind():
    assert orders.next_action(_cod()) == "open"
    assert orders.next_action({**_cod(), "shop_payment": None}) == "remind"   # a normal unpaid order still does


def test_reminder_refused_for_cod_but_pay_link_on_purpose_allowed():
    db = OrdersFake()
    db.rows("deals").append(_cod(lead_id="L1"))
    with patch.object(orders, "_balance_link", AsyncMock(return_value="https://rzp.io/l/x")), \
         patch.object(orders, "notify", AsyncMock(return_value={"sent": True})) as sent:
        with pytest.raises(orders.OrderError, match="cash on delivery"):
            asyncio.run(orders.send_pay_link(db, T, "c1", kind="reminder"))
        sent.assert_not_awaited()
        out = asyncio.run(orders.send_pay_link(db, T, "c1", kind="pay_link"))
    assert out["payment_link"] == "https://rzp.io/l/x" and sent.await_count == 1


def test_remind_all_skips_cod_orders_but_reminds_the_rest():
    db = OrdersFake()
    _open(db, 1)                                     # a normal order waiting for money
    _open(db, 2, shop_payment="cod")                 # a COD shop order: the customer pays at the door
    with patch.object(orders, "notify", AsyncMock(return_value={"sent": True})) as sent, \
         patch.object(orders, "_balance_link", AsyncMock(return_value="https://rzp.io/l/x")):
        out = asyncio.run(orders.remind_all(db, T, dry_run=False))
    assert out["sent"] == 1
    assert sent.await_args.args[2] == "d1"


# ── F2: confirmed COD orders are to pack ──────────────────────────────────────

def test_confirmed_cod_order_is_to_pack():
    assert orders.needs_packing(_cod(cod_confirmed_at=NOW.isoformat()))


@pytest.mark.parametrize("extra", [{}, {"delivery_status": "shipped", "cod_confirmed_at": "x"},
                                   {"stage": "lost", "cod_confirmed_at": "x"}])
def test_unconfirmed_shipped_or_cancelled_cod_order_is_not_to_pack(extra):
    assert not orders.needs_packing(_cod(**extra))


# ── F1: link events on a COD order ────────────────────────────────────────────

def _webhook_db(**deal):
    db = FakeSupabase()
    db.rows("deals").append({**_cod(), "id": "d1", "tenant_id": "t1", "lead_id": "l1", **deal})
    db.rows("leads").append({"id": "l1", "tenant_id": "t1", "phone": "+919800000001"})
    return db


@pytest.mark.asyncio
async def test_expired_link_on_a_cod_order_keeps_the_order():
    """Staff (or the customer) made a pay link and it wasn't used: the customer still pays cash."""
    db = _webhook_db(payment_link="https://rzp.io/l/x")
    with patch.object(intake, "_current_plink_id", return_value=None), \
         patch.object(intake, "get_supabase", return_value=db), \
         patch("app.services.deals.expire_deal_link", return_value=True) as expire, \
         patch("app.services.deals.mark_lost") as lost:
        out = await _handle_deal_payment_event({}, "payment_link.expired", "d1", "t1")
    assert out["status"] == "ok"
    lost.assert_not_called()
    expire.assert_called_once_with("t1", "d1")


@pytest.mark.asyncio
async def test_cod_order_paid_by_link_counts_as_confirmed():
    db = _webhook_db()
    paid = {"payload": {"payment": {"entity": {"id": "pay_1", "amount": 3100}}}}
    with patch("app.services.deals.record_payment",
               return_value={"status": "recorded", "won": True, "deal": {"lead_id": "l1"}, "stock_warnings": []}), \
         patch.object(intake, "get_supabase", return_value=db), \
         patch.object(intake, "_send_invoice_if_asked", AsyncMock(return_value=True)), \
         patch("app.services.meta_cloud.send_cta_url_message", AsyncMock()):
        out = await _handle_deal_payment_event(paid, "payment_link.paid", "d1", "t1")
    assert out == {"status": "ok"}
    assert db.rows("deals")[0]["cod_confirmed_at"]


# ── F4: staff packing vs the 2-hour job ───────────────────────────────────────

from tests.shop_fixture import T1, add_item, make_db  # noqa: E402

PAST = NOW - timedelta(minutes=5)


def _shop_cod_deal(db, did="d1", *, stock=5, delivery="working", confirmed=None, by=NOW + timedelta(hours=1), qty=1):
    if not any(r["id"] == "I1" for r in db.rows("catalog_items")):
        add_item(db, "I1", stock=stock)
    db.rows("deals").append({
        "id": did, "tenant_id": T1, "lead_id": "L1", "stage": "awaiting_payment", "shop_payment": "cod",
        "deal_number": 43, "total_paise": 103000, "paid_paise": 0, "bill_token": "bt", "handover": "courier",
        "delivery_status": delivery, "cod_confirmed_at": confirmed, "cod_confirm_by": by.isoformat() if by else None})
    db.rows("deal_items").append({"deal_id": did, "tenant_id": T1, "catalog_item_id": "I1", "variant_id": None,
                                  "qty": qty, "name": "Saree"})


@pytest.mark.asyncio
async def test_timeout_never_cancels_an_order_staff_marked_packed_or_sent():
    """"working" is where create_bill starts every shop order, so it is still cancelled; ready/shipped are not."""
    db = make_db()
    for did, step in (("n", "none"), ("w", "working"), ("r", "ready"), ("s", "shipped"), ("x", "delivered")):
        _shop_cod_deal(db, did, delivery=step, by=PAST)
    from app.services import shop_cod
    with patch("app.services.deals.mark_lost", return_value={"deal": {}}) as lost, \
         patch.object(shop_cod, "tell", AsyncMock(return_value=True)):
        assert await shop_cod.cancel_unconfirmed(now=NOW, db=db) == 2
    assert sorted(c.args[1] for c in lost.call_args_list) == ["n", "w"]


@pytest.mark.asyncio
async def test_timeout_outside_the_window_still_tells_the_customer():
    db = make_db()
    db.rows("leads")[0]["last_inbound_at"] = (NOW - timedelta(days=3)).isoformat()
    _shop_cod_deal(db, by=PAST)
    from app.services import shop_cod
    with patch("app.services.deals.mark_lost", return_value={"deal": {}}), \
         patch.object(orders, "notify", AsyncMock(return_value={"sent": True})) as sent:
        assert await shop_cod.cancel_unconfirmed(now=NOW, db=db) == 1
    assert sent.await_args.args[2:4] == ("d1", "cod_timeout")


def test_cod_timeout_message_reads_right():
    db = make_db()
    deal = {"id": "d1", "lead_id": "L1", "deal_number": 43, "bill_token": "bt", "total_paise": 103000, "stage": "lost"}
    with patch.object(orders, "_shop_name", return_value="Kelir"):
        text, params = orders.compose(db, T1, deal, "cod_timeout")
    assert text == "Vanakkam Ann, we didn't hear back, so order D-0043 from Kelir is cancelled. Message us here to order again."
    assert params[3] == "it is cancelled as we didn't hear back"


@pytest.mark.asyncio
async def test_packing_an_unconfirmed_cod_order_confirms_it():
    db = make_db()
    _shop_cod_deal(db)
    await orders.move_delivery(db, T1, "d1", "ready", tell_customer=False)
    assert db.rows("deals")[0]["cod_confirmed_at"] and db.rows("deals")[0]["delivery_status"] == "ready"


@pytest.mark.asyncio
async def test_packing_refused_when_the_last_piece_is_held_by_another_order():
    db = make_db()
    _shop_cod_deal(db, "held", stock=1, confirmed=NOW.isoformat())     # confirmed first: holds the only piece
    _shop_cod_deal(db, "d1")
    with pytest.raises(orders.OrderError, match="Saree sold out"):
        await orders.move_delivery(db, T1, "d1", "shipped", courier="DTDC", tell_customer=False)
    assert db.rows("deals")[1]["delivery_status"] == "working"


@pytest.mark.asyncio
async def test_ready_on_a_cod_order_makes_no_pay_link_and_says_cash():
    db = make_db()
    _shop_cod_deal(db, confirmed=NOW.isoformat(), delivery="working")
    with patch.object(orders, "_balance_link", AsyncMock(return_value="https://rzp.io/l/x")) as link, \
         patch.object(orders, "notify", AsyncMock(return_value={"sent": True})) as sent:
        await orders.move_delivery(db, T1, "d1", "ready", handover="pickup")
    link.assert_not_awaited()
    assert sent.await_args.kwargs["pay_link"] is None


# ── F7: staff cancel tells the shop customer ──────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("reason, said", [
    ("Out of stock", "Vanakkam Ann, order D-0043 from Kelir is cancelled as it is out of stock. Sorry about that. "
                     "Message us here to order again."),
    ("Customer changed mind", "Vanakkam Ann, order D-0043 from Kelir is cancelled as you asked. Sorry about that. "
                              "Message us here to order again."),
    ("Other", "Vanakkam Ann, order D-0043 from Kelir is cancelled. Sorry about that. Message us here to order again."),
])
async def test_staff_cancel_of_a_shop_order_tells_the_customer(reason, said):
    """Staff's own note never reaches the customer: only reasons written for them."""
    from app.services import order_refunds
    db = make_db()
    _shop_cod_deal(db, confirmed=NOW.isoformat())
    with patch("app.services.deals.mark_lost", return_value={"deal": {}}), \
         patch.object(orders, "_shop_name", return_value="Kelir"), \
         patch("app.config_dynamic.get_setting", return_value=None):          # WhatsApp not connected: share link
        out = await order_refunds.refund(db, T1, "d1", mode="cancel", amount_paise=None, method=None, reason=reason)
    assert out["cancelled"] and out["message"]["text"] == said


@pytest.mark.asyncio
async def test_staff_cancel_of_a_counter_order_sends_nothing():
    from app.services import order_refunds
    db = make_db()
    _shop_cod_deal(db)
    db.rows("deals")[0]["shop_payment"] = None
    with patch("app.services.deals.mark_lost", return_value={"deal": {}}), \
         patch.object(orders, "notify", AsyncMock()) as sent:
        out = await order_refunds.refund(db, T1, "d1", mode="cancel", amount_paise=None, method=None, reason="Other")
    assert out["message"] is None
    sent.assert_not_awaited()


def test_every_message_kind_can_be_logged():
    """notify logs each send in deal_messages, whose CHECK lists the kinds: a kind missing there makes a message
    that went out look failed (the fake database can't see CHECKs, so read the newest one from the migrations)."""
    import re
    from pathlib import Path
    mig = Path(__file__).resolve().parents[1] / "supabase" / "migrations"
    newest = [p for p in sorted(mig.glob("*.sql")) if "deal_messages_kind_check CHECK" in p.read_text(encoding="utf-8")][-1]
    sql = newest.read_text(encoding="utf-8")
    allowed = set(re.findall(r"'(\w+)'", sql[sql.rindex("deal_messages_kind_check CHECK"):]))
    assert set(orders.TEMPLATE_FOR_KIND) <= allowed, set(orders.TEMPLATE_FOR_KIND) - allowed


def test_shop_orders_never_list_a_payment_reminder_that_will_not_go():
    """send_due_reminders skips shop orders, so the order page must not promise one (a pay-online link sets
    reminders_from on a COD order)."""
    deal = _cod(reminders_from=NOW.isoformat(), reminders_sent=0)
    assert all(u["kind"] != "reminder" for u in orders._upcoming(deal))
    assert any(u["kind"] == "reminder" for u in orders._upcoming({**deal, "shop_payment": None}))


def test_order_list_loads_every_column_the_cod_rules_read():
    """The Orders list and Home load deals with ORDER_SELECT (the fake ignores column lists, so this is
    checked on the text): without shop_payment / cod_confirmed_at, a confirmed COD order is never in
    To pack and its row offers Remind."""
    from app.services.orders import ORDER_SELECT
    cols = {c.strip() for c in ORDER_SELECT.split(",")}
    for needed in ("shop_payment", "cod_confirmed_at", "cod_confirm_by", "delivery_status", "handover", "stage"):
        assert needed in cols, needed
