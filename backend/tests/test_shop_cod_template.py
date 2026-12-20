"""WhatsApp shop COD, production fix F3 (live test on kelirsm, 2026-12-10): the COD "Confirm" message outside
the 24-hour window needs an approved template, and nothing ever submitted one (shop_cod looked for a
"cod_confirm" template no code made), so every such customer fell to a staff call. Now it is one of the order
templates: listed and submitted only for a business with shop COD on, from the Set up templates page (since
2026-12-20 nothing submits it by itself when COD is switched on). Also F8: the shop can't be opened with no way to pay."""
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from app.routes import orders as order_routes
from app.routes import shop as shop_routes
from app.services import orders, shop_cod
from tests.shop_fixture import SETTINGS, T1, make_db

COD_NAME = "anril_cod_confirm"


def test_cod_confirm_is_an_order_template_with_confirm_and_cancel():
    spec = orders.ORDER_TEMPLATES["cod_confirm"]
    assert spec["name"] == COD_NAME and spec["buttons"] == ["Confirm", "Cancel"]
    assert spec["body"].count("{{") == len(spec["examples"]) == 3


@pytest.mark.asyncio
async def test_ask_confirm_outside_the_window_uses_the_submitted_template():
    db = make_db()
    deal = {"id": "d1", "lead_id": "L1", "deal_number": 42, "total_paise": 109900}
    tpl = {"name": COD_NAME, "language": "en", "status": "APPROVED"}
    with patch("app.services.call_details_share._approved_templates", return_value=[tpl]), \
         patch("app.services.meta_cloud.send_template_message",
               AsyncMock(return_value={"messages": [{"id": "w1"}]})) as sent:
        assert await shop_cod.ask_confirm(db, T1, deal, "+919000000001") == "template"
    assert sent.await_args.args[1] == COD_NAME


@pytest.mark.parametrize("cod_on", [True, False])
def test_setup_lists_the_cod_template_only_for_a_shop_with_cod(cod_on):
    with patch("app.config_dynamic.get_setting", return_value=None), \
         patch("app.services.shop_settings.get_shop_settings", return_value={**SETTINGS, "cod_enabled": cod_on}):
        keys = [t["key"] for t in order_routes._template_status(make_db(), T1)]
    assert ("cod_confirm" in keys) is cod_on and "bill" in keys


@pytest.mark.asyncio
async def test_turning_cod_on_submits_only_the_confirm_template():
    db = make_db()
    made = AsyncMock(return_value={})
    with patch("app.config_dynamic.get_setting", return_value=None), \
         patch("app.services.shop_settings.get_shop_settings", return_value={**SETTINGS, "cod_enabled": True}), \
         patch("app.routes.templates.create_template_record", made):
        problems = await order_routes.submit_missing_templates(db, T1, keys={"cod_confirm"})
    assert problems == [] and made.await_count == 1
    assert made.await_args.args[0].name == COD_NAME
    assert [b.text for b in made.await_args.args[0].buttons] == ["Confirm", "Cancel"]


@pytest.mark.asyncio
async def test_an_approved_cod_template_is_not_submitted_again():
    db = make_db()
    db.rows("message_templates").append({"tenant_id": T1, "name": COD_NAME, "status": "APPROVED", "meta_waba_id": None})
    made = AsyncMock(return_value={})
    with patch("app.config_dynamic.get_setting", return_value=None), \
         patch("app.services.shop_settings.get_shop_settings", return_value={**SETTINGS, "cod_enabled": True}), \
         patch("app.routes.templates.create_template_record", made):
        await order_routes.submit_missing_templates(db, T1, keys={"cod_confirm"})
    made.assert_not_awaited()


@pytest.mark.asyncio
async def test_saving_shop_settings_with_cod_on_submits_nothing():
    """Set up templates is the only place templates go to WhatsApp (Prem, 2026-12-20): saving COD on is a plain save."""
    db = make_db()
    body = {**SETTINGS, "cod_enabled": True}
    with patch.object(shop_routes, "get_supabase", return_value=db), \
         patch.object(shop_routes, "save_shop_settings", return_value=body), \
         patch("app.routes.orders.submit_missing_templates", AsyncMock()) as sub:
        out = await shop_routes.put_settings(body, {"tenant_id": T1})
    assert out == body
    sub.assert_not_awaited()


# ── F8: never a shop with no way to pay ───────────────────────────────────────

def test_shop_cannot_open_with_neither_cod_nor_online_payment():
    from app.services.shop_settings import ShopError, save_shop_settings
    with patch("app.services.payment_razorpay.online_ready", return_value=False), \
         patch("app.config_dynamic.invalidate_cache"):
        with pytest.raises(ShopError, match="cash on delivery or connect Razorpay"):
            save_shop_settings(make_db(), T1, {**SETTINGS, "enabled": True, "cod_enabled": False})
        save_shop_settings(make_db(), T1, {**SETTINGS, "enabled": False, "cod_enabled": False})   # closed: fine
        save_shop_settings(make_db(), T1, {**SETTINGS, "enabled": True, "cod_enabled": True})    # COD only: fine


@pytest.mark.parametrize("settings, ready", [
    ({"razorpay_key_id": "k", "razorpay_key_secret": "s"}, True),
    ({"razorpay_key_id": "k"}, False),
    ({"razorpay_oauth_account_id": "acc_1"}, True),
    ({}, False),
])
def test_online_ready_means_pasted_keys_or_a_razorpay_connection(settings, ready):
    from app.services import payment_razorpay, razorpay_oauth
    assert razorpay_oauth.KEY_ACCOUNT == "razorpay_oauth_account_id"
    with patch.object(payment_razorpay, "get_setting", side_effect=lambda k, tenant_id=None: settings.get(k)):
        assert payment_razorpay.online_ready(T1) is ready


@pytest.mark.parametrize("cod_on, row, shown", [
    (True, None, "MISSING"),
    (True, {"status": "PENDING"}, "PENDING"),
    (True, {"status": "APPROVED"}, "APPROVED"),
    (False, {"status": "APPROVED"}, None),            # COD off: nothing to show
])
def test_shop_settings_say_whether_the_cod_confirm_message_is_approved(cod_on, row, shown):
    db = make_db()
    if row:
        db.rows("message_templates").append({"tenant_id": T1, "name": COD_NAME, "meta_waba_id": None, **row})
    with patch.object(shop_routes, "get_supabase", return_value=db), \
         patch.object(shop_routes, "get_shop_settings", return_value={**SETTINGS, "cod_enabled": cod_on}), \
         patch("app.services.shop_settings.get_shop_settings", return_value={**SETTINGS, "cod_enabled": cod_on}), \
         patch("app.config_dynamic.get_setting", return_value=None), \
         patch("app.services.payment_razorpay.online_ready", return_value=True):
        assert shop_routes.get_settings({"tenant_id": T1})["cod_confirm_message"] == shown
