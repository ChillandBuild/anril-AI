"""WhatsApp shop, step 1 (Task 5): the Razorpay link can send the browser back to the shop's order page,
an unpaid shop order is cancelled when its link expires (staff orders keep waiting), and a paid shop
order gets a "View order" button and, when its stock was gone, a bell to the owner."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.routes import intake
from app.routes.intake import _handle_deal_payment_event
from app.services import alert_events, payment_razorpay

PAID = {"payload": {"payment": {"entity": {"id": "pay_1", "amount": 109900}}}}
SHOP = {"shop_payment": "online", "deal_number": 42, "bill_token": "bt_1", "paid_paise": 0}


def _ok_response():
    return SimpleNamespace(is_success=True, status_code=200,
                           json=lambda: {"short_url": "https://rzp.io/i/x", "id": "plink_1", "expire_by": 1900000000})


async def _make_link(**extra):
    post = AsyncMock(return_value=_ok_response())
    with patch.object(payment_razorpay, "_post", post):
        await payment_razorpay.create_payment_link(
            idempotency_key="k", notes={"deal_id": "d1"}, amount_paise=109900,
            customer_name="Priya", customer_phone="+919800000001", description="D-0042", tenant_id="t1", **extra,
        )
    return post.await_args.kwargs["json"]


@pytest.mark.asyncio
async def test_callback_url_sent_when_given():
    sent = await _make_link(callback_url="https://www.anrilaitech.com/shop/tok/order/bt_1")
    assert sent["callback_url"] == "https://www.anrilaitech.com/shop/tok/order/bt_1"
    assert sent["callback_method"] == "get"


@pytest.mark.asyncio
async def test_no_callback_by_default():
    sent = await _make_link()
    assert "callback_url" not in sent
    assert "callback_method" not in sent


@pytest.mark.asyncio
async def test_expired_shop_order_is_cancelled():
    with patch.object(intake, "_current_plink_id", return_value=None), \
         patch.object(intake, "_shop_deal", return_value=SHOP), \
         patch("app.services.deals.expire_deal_link") as expire, \
         patch("app.services.deals.mark_lost", return_value={"deal": {}, "stock_warnings": []}) as lost:
        out = await _handle_deal_payment_event({}, "payment_link.expired", "d1", "t1")
    assert out["status"] == "ok"
    lost.assert_called_once_with("t1", "d1", "Not paid in 24 hours", only_from=("quoted", "awaiting_payment"), only_unstarted=True)
    expire.assert_not_called()


@pytest.mark.asyncio
async def test_expired_staff_order_keeps_waiting():
    with patch.object(intake, "_current_plink_id", return_value=None), \
         patch.object(intake, "_shop_deal", return_value=None), \
         patch("app.services.deals.expire_deal_link", return_value=True) as expire, \
         patch("app.services.deals.mark_lost") as lost:
        out = await _handle_deal_payment_event({}, "payment_link.expired", "d1", "t1")
    assert out["status"] == "ok"
    expire.assert_called_once_with("t1", "d1")
    lost.assert_not_called()


def _leads_db():
    db = MagicMock()
    db.table.return_value.select.return_value.eq.return_value.eq.return_value.maybe_single.return_value.execute.return_value = (
        SimpleNamespace(data={"phone": "+919800000001"})
    )
    return db


def _paid(warnings=()):
    return {"status": "recorded", "won": True, "deal": {"lead_id": "l1"}, "stock_warnings": list(warnings)}


@pytest.mark.asyncio
async def test_paid_webhook_on_shop_order_records_payment():
    invoice = AsyncMock(return_value=True)
    with patch("app.services.deals.record_payment", return_value=_paid()) as record, \
         patch.object(intake, "get_supabase", return_value=_leads_db()), \
         patch.object(intake, "_shop_deal", return_value=SHOP), \
         patch.object(intake, "_send_invoice_if_asked", invoice), \
         patch("app.services.meta_cloud.send_cta_url_message", AsyncMock()):
        out = await _handle_deal_payment_event(PAID, "payment_link.paid", "d1", "t1")
    assert out == {"status": "ok"}
    record.assert_called_once_with("t1", "d1", 109900, "razorpay", razorpay_payment_id="pay_1")
    invoice.assert_awaited_once_with("t1", "d1")


@pytest.mark.asyncio
async def test_paid_shop_order_sends_view_order_button():
    cta = AsyncMock()
    with patch("app.services.deals.record_payment", return_value=_paid()), \
         patch.object(intake, "get_supabase", return_value=_leads_db()), \
         patch.object(intake, "_shop_deal", return_value=SHOP), \
         patch.object(intake, "_send_invoice_if_asked", AsyncMock(return_value=True)), \
         patch("app.services.meta_cloud.send_cta_url_message", cta), \
         patch.dict("os.environ", {"FRONTEND_URL": "https://shop.example"}):
        await _handle_deal_payment_event(PAID, "payment_link.paid", "d1", "t1")
    cta.assert_awaited_once()
    kwargs = cta.await_args.kwargs
    assert kwargs["button_text"] == "View order"
    assert kwargs["button_url"] == "https://shop.example/bill/bt_1"
    assert kwargs["to_number"] == "+919800000001"


@pytest.mark.asyncio
async def test_paid_staff_order_gets_no_view_order_button():
    cta = AsyncMock()
    with patch("app.services.deals.record_payment", return_value=_paid()), \
         patch.object(intake, "get_supabase", return_value=_leads_db()), \
         patch.object(intake, "_shop_deal", return_value=None), \
         patch.object(intake, "_send_invoice_if_asked", AsyncMock(return_value=True)), \
         patch("app.services.meta_cloud.send_cta_url_message", cta):
        await _handle_deal_payment_event(PAID, "payment_link.paid", "d1", "t1")
    cta.assert_not_awaited()


@pytest.mark.asyncio
async def test_view_order_failure_never_breaks_the_payment():
    with patch("app.services.deals.record_payment", return_value=_paid()), \
         patch.object(intake, "get_supabase", return_value=_leads_db()), \
         patch.object(intake, "_shop_deal", return_value=SHOP), \
         patch.object(intake, "_send_invoice_if_asked", AsyncMock(return_value=True)), \
         patch("app.services.meta_cloud.send_cta_url_message", AsyncMock(side_effect=RuntimeError("outside window"))):
        out = await _handle_deal_payment_event(PAID, "payment_link.paid", "d1", "t1")
    assert out == {"status": "ok"}


@pytest.mark.asyncio
async def test_paid_shop_order_oversold_alerts_owner():
    warnings = [{"catalog_item_id": "i1", "name": "Red cotton kurti", "available": 0}]
    with patch("app.services.deals.record_payment", return_value=_paid(warnings)), \
         patch.object(intake, "get_supabase", return_value=_leads_db()), \
         patch.object(intake, "_shop_deal", return_value=SHOP), \
         patch.object(intake, "_send_invoice_if_asked", AsyncMock(return_value=True)), \
         patch("app.services.meta_cloud.send_cta_url_message", AsyncMock()), \
         patch.object(alert_events, "shop_order_alert") as alert:
        await _handle_deal_payment_event(PAID, "payment_link.paid", "d1", "t1")
    alert.assert_called_once()
    kwargs = alert.call_args.kwargs
    assert kwargs["deal_id"] == "d1"
    assert kwargs["title"] == "Paid order is short of stock"
    assert kwargs["text"] == "D-0042 was paid but Red cotton kurti is out of stock. Restock or refund it."


@pytest.mark.asyncio
async def test_paid_shop_order_with_stock_sends_no_alert():
    with patch("app.services.deals.record_payment", return_value=_paid()), \
         patch.object(intake, "get_supabase", return_value=_leads_db()), \
         patch.object(intake, "_shop_deal", return_value=SHOP), \
         patch.object(intake, "_send_invoice_if_asked", AsyncMock(return_value=True)), \
         patch("app.services.meta_cloud.send_cta_url_message", AsyncMock()), \
         patch.object(alert_events, "shop_order_alert") as alert:
        await _handle_deal_payment_event(PAID, "payment_link.paid", "d1", "t1")
    alert.assert_not_called()


def test_shop_order_alert_tells_each_money_viewer():
    told = []
    with patch.object(alert_events, "money_viewers", return_value=["u1", "u2"]), \
         patch("app.services.notify.notify_user", side_effect=lambda *a, **k: told.append((a, k))):
        n = alert_events.shop_order_alert(MagicMock(), "t1", deal_id="d1", title="T", text="X")
    assert n == 2
    assert told[0][0][:5] == ("t1", "u1", "shop_order", "T", "X")
    assert told[0][1]["push_url"] == "/dashboard/deals/orders/d1"


def test_shop_order_alert_never_raises():
    with patch.object(alert_events, "money_viewers", side_effect=RuntimeError("db down")):
        assert alert_events.shop_order_alert(MagicMock(), "t1", deal_id="d1", title="T", text="X") == 0


def test_shop_deal_only_for_shop_source():
    def db_with(row):
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.maybe_single.return_value.execute.return_value = (
            SimpleNamespace(data=row)
        )
        return db
    with patch.object(intake, "get_supabase", return_value=db_with({"shop_payment": None, "deal_number": 1})):
        assert intake._shop_deal("t1", "d1") is None
    with patch.object(intake, "get_supabase", return_value=db_with(SHOP)):
        assert intake._shop_deal("t1", "d1") == SHOP
    with patch.object(intake, "get_supabase", side_effect=RuntimeError("down")):
        assert intake._shop_deal("t1", "d1") is None


@pytest.mark.asyncio
async def test_expired_partly_paid_shop_order_keeps_waiting():
    """Money on the order: the link dying must never cancel it (review finding, Task 5)."""
    with patch.object(intake, "_current_plink_id", return_value=None), \
         patch.object(intake, "_shop_deal", return_value=dict(SHOP, paid_paise=50000)), \
         patch("app.services.deals.expire_deal_link", return_value=True) as expire, \
         patch("app.services.deals.mark_lost") as lost:
        out = await _handle_deal_payment_event({}, "payment_link.expired", "d1", "t1")
    assert out["status"] == "ok"
    expire.assert_called_once_with("t1", "d1")
    lost.assert_not_called()


@pytest.mark.asyncio
async def test_stale_expired_event_never_cancels_a_shop_order():
    payload = {"payload": {"payment_link": {"entity": {"id": "plink_old"}}}}
    with patch.object(intake, "_current_plink_id", return_value="plink_new"), \
         patch.object(intake, "_shop_deal", return_value=SHOP), \
         patch("app.services.deals.expire_deal_link") as expire, \
         patch("app.services.deals.mark_lost") as lost:
        out = await _handle_deal_payment_event(payload, "payment_link.expired", "d1", "t1")
    assert out["status"] == "ignored"
    expire.assert_not_called()
    lost.assert_not_called()


@pytest.mark.asyncio
async def test_part_payment_on_shop_order_sends_no_view_order_button():
    cta, send = AsyncMock(), AsyncMock()
    part = {"status": "recorded", "won": False, "deal": {"lead_id": "l1", "total_paise": 200000, "paid_paise": 109900},
            "stock_warnings": []}
    with patch("app.services.deals.record_payment", return_value=part), \
         patch.object(intake, "get_supabase", return_value=_leads_db()), \
         patch.object(intake, "_shop_deal", return_value=SHOP), \
         patch.object(intake, "send_whatsapp", send), \
         patch("app.services.meta_cloud.send_cta_url_message", cta):
        out = await _handle_deal_payment_event(PAID, "payment_link.paid", "d1", "t1")
    assert out == {"status": "ok"}
    send.assert_awaited_once()          # the part-payment receipt still goes
    cta.assert_not_awaited()


@pytest.mark.asyncio
async def test_short_stock_alert_failure_never_fails_the_webhook():
    warnings = [{"catalog_item_id": "i1", "name": "Red cotton kurti", "available": 0}]
    with patch("app.services.deals.record_payment", return_value=_paid(warnings)), \
         patch.object(intake, "get_supabase", return_value=_leads_db()), \
         patch.object(intake, "_shop_deal", return_value=SHOP), \
         patch.object(intake, "_alert_shop_short_stock", side_effect=RuntimeError("boom")), \
         patch.object(intake, "_send_invoice_if_asked", AsyncMock(return_value=True)), \
         patch("app.services.meta_cloud.send_cta_url_message", AsyncMock()):
        out = await _handle_deal_payment_event(PAID, "payment_link.paid", "d1", "t1")
    assert out == {"status": "ok"}
