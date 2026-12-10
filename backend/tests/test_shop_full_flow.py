"""WhatsApp shop, production fixes (live test on kelirsm, 2026-12-10): whole journeys end to end on the real
order code (orders fake + the SQL stand-ins), with a second business in the same database that must come
through untouched. Each journey is the one a customer or a shop owner actually walks:
1. cart → COD order → Confirm → shipped → delivered → cash recorded;
2. COD order → "Pay online now" → Razorpay webhook → paid, the COD charge off, confirmed;
3. COD order shipped → staff "Send pay link" at the door → paid in full, the COD charge kept."""
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest

from app.routes import intake
from app.services import orders, shop_catalog, shop_cod, shop_orders
from tests.test_orders import T
from tests.test_shop_orders import LEAD, LINK, TOKEN, _deal, _place, db, run, shop_env  # noqa: F401  (fixtures)

OTHER = "tenant-other"


@pytest.fixture
def second_business(db):
    """Same product name, same customer phone, its own COD order waiting: nothing here may change."""
    db.add("catalog_items", id="kurti-2", tenant_id=OTHER, name="Red cotton kurti", item_type="product",
           price_paise=89900, gst_rate=5, stock_quantity=None, status="ready")
    db.add("catalog_item_variants", id="kurti-2-l", tenant_id=OTHER, catalog_item_id="kurti-2", size="L",
           colour="Red", stock_quantity=1, price_paise=None, sort_order=0)
    db.add("leads", id="lead-priya-2", tenant_id=OTHER, phone="+919840012345", name="Priya S", deleted_at=None)
    db.add("deals", id="other-deal", tenant_id=OTHER, lead_id="lead-priya-2", deal_number=7, stage="awaiting_payment",
           shop_payment="cod", total_paise=93900, paid_paise=0, delivery_status="working", handover="courier",
           cod_confirmed_at=None, cod_confirm_by="2099-01-01T00:00:00+00:00", bill_token="other-bt", source="whatsapp")
    db.rows("deal_items").append({"id": "other-line", "deal_id": "other-deal", "tenant_id": OTHER,
                                  "catalog_item_id": "kurti-2", "variant_id": "kurti-2-l", "qty": 1,
                                  "name": "Red cotton kurti", "unit_price_paise": 89900, "gst_rate": 5})
    snapshot = {t: [dict(r) for r in db.rows(t) if r.get("tenant_id") == OTHER]
                for t in ("deals", "deal_items", "catalog_item_variants", "deal_payments", "deal_messages")}

    def untouched():
        now = {t: [dict(r) for r in db.rows(t) if r.get("tenant_id") == OTHER] for t in snapshot}
        assert now == snapshot
    return untouched


def _variant(db, vid="kurti-l"):
    return next(v for v in db.rows("catalog_item_variants") if v["id"] == vid)


def _webhook(db, deal_id, amount, pay_id="pay_1"):
    paid = {"payload": {"payment": {"entity": {"id": pay_id, "amount": amount}}}}
    with patch.object(intake, "get_supabase", return_value=db), \
         patch("app.services.deals.get_supabase", return_value=db), \
         patch.object(intake, "_send_invoice_if_asked", AsyncMock(return_value=True)), \
         patch.object(intake, "_send_shop_view_order", AsyncMock()):
        return run(intake._handle_deal_payment_event(paid, "payment_link.paid", deal_id, T))


def test_customer_to_cash_full_flow(db, shop_env, second_business):
    _place(db, payment="cod")
    deal = _deal(db)
    assert deal["cod_confirm_by"] and deal["stage"] == "awaiting_payment"
    assert orders.next_action(deal) == "open" and not orders.needs_packing(deal)       # waits for Confirm
    assert shop_cod.confirm(db, T, deal["id"])["status"] == "confirmed"               # customer taps Confirm
    assert shop_catalog.held_qty(db, T, "kurti", "kurti-l") == 1                       # the piece is held
    assert orders.needs_packing(deal) and orders.next_action(deal) == "tracking"       # To pack, no Remind

    run(orders.move_delivery(db, T, deal["id"], "shipped", courier="DTDC", tracking_id="X1"))
    assert shop_env["notify"].await_args.args[3] == "shipped"
    later = deal["cod_confirm_by"]
    with patch("app.services.deals.mark_lost") as lost:                                # the clock passes
        from datetime import datetime
        run(shop_cod.cancel_unconfirmed(now=datetime.fromisoformat(later) + timedelta(hours=3), db=db))
    lost.assert_not_called()

    run(orders.move_delivery(db, T, deal["id"], "delivered"))
    run(orders.take_payment(db, T, deal["id"], deal["total_paise"], "cash"))            # the courier's cash
    assert deal["stage"] == "won" and deal["paid_paise"] == deal["total_paise"]
    assert _variant(db)["stock_quantity"] == 0                                         # taken once, at won
    assert shop_catalog.held_qty(db, T, "kurti", "kurti-l") == 0                       # no longer held
    assert any(i["name"] == "Cash on delivery charge" for i in db.rows("deal_items") if i["deal_id"] == deal["id"])
    second_business()


def test_cod_switched_to_online_is_confirmed_and_paid(db, shop_env, second_business):
    _place(db, payment="cod")
    deal = _deal(db)
    total = deal["total_paise"]
    assert shop_orders.status(db, T, "lead-priya", deal["bill_token"])["pay_online_paise"] == total - 4000
    assert run(shop_orders.pay_online(db, T, LEAD, TOKEN, deal["bill_token"])) == {"pay_url": LINK}
    assert shop_env["link_calls"][-1]["amount_paise"] == total - 4000

    assert _webhook(db, deal["id"], total - 4000) == {"status": "ok"}
    assert deal["stage"] == "won" and deal["total_paise"] == deal["paid_paise"] == total - 4000
    assert deal["cod_confirmed_at"]
    assert all(i["name"] != "Cash on delivery charge" for i in db.rows("deal_items") if i["deal_id"] == deal["id"])
    assert _variant(db)["stock_quantity"] == 0
    assert shop_orders.status(db, T, "lead-priya", deal["bill_token"])["state"] == "paid"
    assert _webhook(db, deal["id"], total - 4000) == {"status": "ignored", "detail": "already recorded"}   # replay
    assert deal["total_paise"] == total - 4000 and _variant(db)["stock_quantity"] == 0
    second_business()


def test_pay_link_at_door_for_cod(db, shop_env, second_business):
    _place(db, payment="cod")
    deal = _deal(db)
    total = deal["total_paise"]
    shop_cod.confirm(db, T, deal["id"])
    run(orders.move_delivery(db, T, deal["id"], "shipped", courier="DTDC"))
    with patch.object(shop_orders.payment_razorpay, "online_ready", return_value=True):
        assert shop_orders.status(db, T, "lead-priya", deal["bill_token"])["can_pay_online"] is False   # on its way
    run(orders.send_pay_link(db, T, deal["id"], kind="pay_link"))                       # the customer asks the driver
    assert shop_env["link_calls"][-1].get("amount_paise") in (None, total)

    assert _webhook(db, deal["id"], total) == {"status": "ok"}
    assert deal["stage"] == "won" and deal["total_paise"] == deal["paid_paise"] == total   # COD charge kept
    second_business()
