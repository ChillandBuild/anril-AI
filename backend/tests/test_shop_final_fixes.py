"""WhatsApp shop, step 1: fixes from the final whole-change review.
C1 the shop hook stamps leads.last_inbound_at, so COD confirm buttons go out inside the 24-hour window;
C2 staff see the address / COD state and can confirm a COD order after phoning;
I1 a line that can't be bought any more is dropped from the cart instead of blocking checkout for good;
I2 an abandoned online order's goods go back into an empty cart when it is cancelled;
I3 payment-setup errors reach the customer in plain words and the owner gets a bell;
I4 an old COD Cancel button can't drop a confirmed or shipped order."""
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.routes import intake, webhook
from app.services import orders, shop_cart, shop_cod, shop_orders
from app.services.shop_settings import ShopError
from tests.fake_supabase import FakeSupabase

T, LEAD, PHONE = "t1", "lead-1", "+919840012345"


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def db():
    db = FakeSupabase()
    db.rows("leads").append({"id": LEAD, "tenant_id": T, "name": "Priya S", "phone": PHONE, "deleted_at": None,
                             "last_inbound_at": None})
    return db


# ── C1 ──────────────────────────────────────────────────────────────────────────

def test_shop_hook_stamps_last_inbound_at(db):
    with patch("app.services.shop_chat.handle", AsyncMock(return_value=True)):
        assert run(webhook._handle_shop_message(db, T, LEAD, PHONE, "text", {}, "Hi", True)) is True
    stamped = db.rows("leads")[0]["last_inbound_at"]
    assert stamped and datetime.fromisoformat(stamped) > datetime.now(timezone.utc) - timedelta(minutes=1)


def test_other_buttons_are_not_stamped_here(db):
    msg = {"interactive": {"button_reply": {"id": "bk_yes:b1"}}}
    run(webhook._handle_shop_message(db, T, LEAD, PHONE, "interactive", msg, "", False))
    assert db.rows("leads")[0]["last_inbound_at"] is None


def test_new_customer_flow_gets_confirm_buttons(db):
    """Hi → (stamp) → COD order → ask_confirm sees an open window and sends buttons, not a staff bell."""
    with patch("app.services.shop_chat.handle", AsyncMock(return_value=True)):
        run(webhook._handle_shop_message(db, T, LEAD, PHONE, "text", {}, "Hi", True))
    deal = {"id": "d1", "tenant_id": T, "lead_id": LEAD, "deal_number": 42, "total_paise": 113900}
    with patch("app.services.meta_cloud.send_interactive_buttons", AsyncMock(return_value={"messages": [{"id": "w"}]})) as btn:
        assert run(shop_cod.ask_confirm(db, T, deal, PHONE)) == "buttons"
    btn.assert_awaited_once()


# ── C2 ──────────────────────────────────────────────────────────────────────────

def _cod_deal(db, **extra):
    row = {"id": "d1", "tenant_id": T, "lead_id": LEAD, "deal_number": 42, "stage": "awaiting_payment",
           "shop_payment": "cod", "cod_confirm_by": "2099-01-01T00:00:00+00:00", "cod_confirmed_at": None,
           "delivery_status": "working", "total_paise": 113900, "bill_token": "bt1"}
    row.update(extra)
    db.rows("deals").append(row)
    return row


def test_staff_confirm_claims_once(db):
    _cod_deal(db)
    assert shop_cod.staff_confirm(db, T, "d1")["status"] == "confirmed"
    assert db.rows("deals")[0]["cod_confirmed_at"]
    assert shop_cod.staff_confirm(db, T, "d1")["status"] == "not_open"


def test_staff_confirm_refuses_job_claimed_or_other_tenant(db):
    _cod_deal(db, cod_confirm_by=None)                      # the 2-hour job already claimed it
    assert shop_cod.staff_confirm(db, T, "d1")["status"] == "not_open"
    db.rows("deals")[0]["cod_confirm_by"] = "2099-01-01T00:00:00+00:00"
    assert shop_cod.staff_confirm(db, "t2", "d1")["status"] == "not_open"


def test_order_detail_carries_shop_fields():
    src = Path(orders.__file__).read_text(encoding="utf-8")
    block = src[src.index("def order_detail"):src.index("def order_detail") + 6000]
    for key in ('"ship_to": deal.get("ship_to")', '"cod_confirm_by"', '"cod_confirmed_at"', '"payment": deal.get("shop_payment")'):
        assert key in block, key


def test_payment_reminders_skip_shop_orders():
    src = Path(orders.__file__).read_text(encoding="utf-8")
    start = src.index("def send_due_reminders")
    assert '.is_("shop_payment", "null")' in src[start:start + 2500]


# ── I1 ──────────────────────────────────────────────────────────────────────────

def test_unavailable_line_is_dropped_from_the_cart(db):
    db.rows("shop_carts").append({"tenant_id": T, "lead_id": LEAD, "lines": [
        {"item_id": "gone", "variant_id": None, "qty": 1}, {"item_id": "ok", "variant_id": None, "qty": 1}]})
    db.rows("catalog_items").append({"id": "ok", "tenant_id": T, "name": "Kurti", "status": "ready",
                                     "item_type": "product", "price_paise": 100000, "stock_quantity": None,
                                     "gst_rate": 5, "attributes": {}})
    settings = {"delivery_charge_paise": 0, "free_above_paise": None, "cod_enabled": False,
                "cod_charge_paise": 0, "cod_max_paise": None}
    with patch("app.services.shop_catalog.photos_of", return_value={}):
        out = shop_cart.view(db, T, LEAD, settings)
    assert [l["item_id"] for l in out["lines"]] == ["ok"]
    assert db.rows("shop_carts")[0]["lines"] == [{"item_id": "ok", "variant_id": None, "qty": 1}]


# ── I2 ──────────────────────────────────────────────────────────────────────────

def test_restore_puts_goods_back_into_an_empty_cart(db):
    db.rows("deal_items").extend([
        {"id": "i1", "tenant_id": T, "deal_id": "d1", "catalog_item_id": "kurti", "variant_id": "v-l", "qty": 2},
        {"id": "i2", "tenant_id": T, "deal_id": "d1", "catalog_item_id": None, "variant_id": None, "qty": 1}])
    shop_cart.restore_from_order(db, T, LEAD, "d1")
    assert shop_cart.get_lines(db, T, LEAD) == [{"item_id": "kurti", "variant_id": "v-l", "qty": 2}]


def test_restore_leaves_a_new_cart_alone(db):
    db.rows("shop_carts").append({"tenant_id": T, "lead_id": LEAD, "lines": [{"item_id": "new", "variant_id": None, "qty": 1}]})
    db.rows("deal_items").append({"id": "i1", "tenant_id": T, "deal_id": "d1", "catalog_item_id": "kurti",
                                  "variant_id": None, "qty": 1})
    shop_cart.restore_from_order(db, T, LEAD, "d1")
    assert shop_cart.get_lines(db, T, LEAD)[0]["item_id"] == "new"


@pytest.mark.asyncio
async def test_expiry_cancel_restores_the_cart():
    shop = {"shop_payment": "online", "deal_number": 42, "bill_token": "bt1", "paid_paise": 0, "lead_id": LEAD}
    with patch.object(intake, "_current_plink_id", return_value=None), \
         patch.object(intake, "_shop_deal", return_value=shop), \
         patch.object(intake, "get_supabase", return_value=MagicMock()), \
         patch("app.services.deals.mark_lost", return_value={"deal": {}, "stock_warnings": []}), \
         patch("app.services.shop_cart.restore_from_order") as restore:
        await intake._handle_deal_payment_event({}, "payment_link.expired", "d1", T)
    restore.assert_called_once()
    assert restore.call_args.args[1:] == (T, LEAD, "d1")


# ── I3 ──────────────────────────────────────────────────────────────────────────

def test_payment_setup_error_is_plain_for_the_customer_and_alerts_the_owner(db):
    lead = {"tenant_id": T, "lead_id": LEAD, "name": "Priya S", "phone": PHONE}
    body = {"client_ref": "ref-shop-0009", "payment": "online",
            "address": {"name": "Priya S", "phone": "9840012345", "line1": "14 Road", "city": "Coimbatore",
                        "state": "Tamil Nadu", "pincode": "641018"}}
    with patch.object(shop_orders, "get_shop_settings", return_value={"delivery_charge_paise": 0, "free_above_paise": None,
                                                                       "cod_enabled": False, "cod_charge_paise": 0,
                                                                       "cod_max_paise": None}), \
         patch.object(shop_orders, "_goods", return_value=[{"catalog_item_id": "k", "variant_id": None, "qty": 1,
                                                            "name": "Kurti", "unit_price_paise": 100, "gst_rate": 0}]), \
         patch.object(shop_orders.orders, "create_bill", AsyncMock(side_effect=orders.OrderError(orders.LINK_NOT_SET_UP))), \
         patch("app.services.payment_razorpay.online_ready", return_value=True),          patch("app.services.alert_events.shop_order_alert") as alert:   # keys saved, but Razorpay refuses them
        with pytest.raises(ShopError) as e:
            run(shop_orders.place(db, T, lead, "tok", body))
    assert str(e.value) == shop_orders.ONLINE_PAY_DOWN_NO_COD   # this shop has COD off: never promise it
    assert "Settings" not in str(e.value)
    alert.assert_called_once()


# ── I4 ──────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("extra", [{"cod_confirmed_at": "2026-12-03T10:00:00+00:00"},
                                   {"delivery_status": "shipped"}])
def test_old_cancel_button_cannot_drop_a_confirmed_or_shipped_order(db, extra):
    _cod_deal(db, **extra)
    with patch("app.services.deals.mark_lost") as lost, \
         patch.object(shop_cod, "_send_text", AsyncMock(return_value=True)) as said, \
         patch("app.services.alert_events.shop_order_alert") as alert:
        assert run(shop_cod.handle_button(db, T, PHONE, "cod_no:d1")) is True
    lost.assert_not_called()
    assert "already confirmed" in said.await_args.args[4]
    alert.assert_called_once()


def test_cancel_before_confirm_still_cancels(db):
    _cod_deal(db)
    with patch("app.services.deals.mark_lost", return_value={"deal": {}}) as lost, \
         patch.object(shop_cod, "_send_text", AsyncMock(return_value=True)):
        assert run(shop_cod.handle_button(db, T, PHONE, "cod_no:d1")) is True
    lost.assert_called_once()
