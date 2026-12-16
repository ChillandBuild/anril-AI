"""Part 2, step 4: WhatsApp's own cart. A business on In chat whose WhatsApp catalogue is on gets WhatsApp's
catalogue screen on View catalogue; the cart the customer sends back (an "order" message) lands in the same
Anril cart the lists fill. Meta's ids are Anril's own item / size ids; anything else, another business's id,
Meta's price and a quantity over the stock are never trusted."""
import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.routes import webhook
from app.services import shop_cart, shop_chat, shop_chat_menu
from tests.shop_fixture import T1, T2, add_item, add_variant, make_db

LEAD, PHONE = "L1", "+919000000001"
ON = {"enabled": True, "banner_url": None, "categories": [], "delivery_charge_paise": 4000,
      "free_above_paise": None, "cod_enabled": True, "cod_charge_paise": 0, "cod_max_paise": None}
CATALOG = ("cat-1", "tok")


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def db():
    db = make_db()
    add_item(db, "geo", name="Geometry box", price=8000, stock=2)
    add_item(db, "tee", name="School T-shirt", price=25000)
    add_variant(db, "tee-m", "tee", size="M", stock=4)
    add_item(db, "x1", tenant=T2, name="Other shop's notebook", price=100, stock=5)
    add_variant(db, "x1-m", "x1", tenant=T2, size="M", stock=5)
    return db


@pytest.fixture
def sent():
    catalog = AsyncMock(return_value={"messages": [{"id": "wamid.c"}]})
    lists = AsyncMock(return_value={"messages": [{"id": "wamid.l"}]})
    buttons = AsyncMock(return_value={"messages": [{"id": "wamid.b"}]})
    text = AsyncMock(return_value="wamid.t")
    with patch("app.services.meta_cloud.send_catalog_link", catalog), \
         patch("app.services.meta_cloud.send_list_message", lists), \
         patch("app.services.meta_cloud.send_interactive_buttons", buttons), \
         patch("app.services.ai_reply.send_whatsapp", text), \
         patch.object(shop_chat, "_shop_name", return_value="Meena Books"), \
         patch.object(shop_chat, "_automatic_allowed", return_value=True), \
         patch.object(shop_chat_menu.meta_catalog, "linked_catalog", return_value=CATALOG):
        yield {"catalog": catalog, "list": lists, "buttons": buttons, "text": text}


def tap(db, payload="", text="", order=None, mode="chat", catalogue_on=True, settings=ON):
    with patch.object(shop_chat, "get_shop_settings", return_value=dict(settings)), \
         patch("app.services.shop_settings.order_mode", return_value=mode), \
         patch.object(shop_chat_menu.meta_catalog, "connection", return_value=CATALOG if catalogue_on else None):
        return run(shop_chat.handle(db, T1, LEAD, PHONE, payload, text, False, order=order))


def order(*items, catalog_id="cat-1"):
    return {"catalog_id": catalog_id, "product_items": [
        {"product_retailer_id": rid, "quantity": qty, "item_price": 1, "currency": "INR"} for rid, qty in items]}


def last_words(sent) -> str:
    calls = [c for m in ("buttons", "text") for c in sent[m].call_args_list]
    return calls[-1].args[1] if calls else ""


def test_view_catalogue_sends_whatsapps_catalogue_when_it_is_on(db, sent):
    assert tap(db, "shop:catalogue") is True
    assert sent["catalog"].called and not sent["list"].called


def test_catalogue_off_keeps_anrils_lists(db, sent):
    tap(db, "shop:catalogue", catalogue_on=False)
    assert sent["list"].called and not sent["catalog"].called


def test_a_failed_catalogue_send_falls_back_to_the_lists(db, sent):
    sent["catalog"].side_effect = RuntimeError("number not linked to the catalogue")
    assert tap(db, "shop:catalogue") is True
    assert sent["list"].called


def test_a_whatsapp_cart_fills_the_same_cart_at_anrils_prices(db, sent):
    assert tap(db, order=order(("geo", 2), ("tee-m", 1))) is True
    assert shop_cart.get_lines(db, T1, LEAD) == [{"item_id": "geo", "variant_id": None, "qty": 2},
                                                 {"item_id": "tee", "variant_id": "tee-m", "qty": 1}]
    assert "₹160" in last_words(sent) and "₹250" in last_words(sent)       # never Meta's item_price of 1
    assert [b["title"] for b in sent["buttons"].call_args.args[2]] == ["Order", "Add more", "View cart"]


def test_unknown_and_other_business_ids_are_skipped_and_said(db, sent):
    tap(db, order=order(("geo", 1), ("x1", 1), ("x1-m", 1), ("nope", 3)))
    assert shop_cart.get_lines(db, T1, LEAD) == [{"item_id": "geo", "variant_id": None, "qty": 1}]
    assert "not available" in last_words(sent)


def test_a_cart_of_only_unknown_ids_gets_an_answer_not_the_ai(db, sent):
    assert tap(db, order=order(("x1", 1))) is True
    assert shop_cart.get_lines(db, T1, LEAD) == [] and "not available" in last_words(sent)


def test_more_than_the_stock_is_cut_to_what_is_left_and_said(db, sent):
    tap(db, order=order(("geo", 5)))
    assert shop_cart.get_lines(db, T1, LEAD) == [{"item_id": "geo", "variant_id": None, "qty": 2}]
    assert "only 2" in last_words(sent).lower()


def test_the_same_cart_sent_twice_does_not_double(db, sent):
    tap(db, order=order(("geo", 2)))
    tap(db, order=order(("geo", 2)))
    assert shop_cart.get_lines(db, T1, LEAD) == [{"item_id": "geo", "variant_id": None, "qty": 2}]


def test_a_cart_from_another_catalogue_is_refused(db, sent):
    assert tap(db, order=order(("geo", 1), catalog_id="cat-other")) is True
    assert shop_cart.get_lines(db, T1, LEAD) == [] and "not available" in last_words(sent)


def test_a_cart_while_the_shop_is_off_is_answered_not_sent_to_the_ai(db, sent):
    assert tap(db, order=order(("geo", 1)), settings={**ON, "enabled": False}) is True
    assert shop_cart.get_lines(db, T1, LEAD) == [] and sent["text"].called


def test_the_webhook_hands_an_order_to_the_shop(db):
    handle = AsyncMock(return_value=True)
    msg = {"type": "order", "order": order(("geo", 1))}
    with patch.object(shop_chat, "handle", handle):
        assert run(webhook._handle_shop_message(db, T1, LEAD, PHONE, "order", msg, "Sent a cart", False)) is True
    assert handle.call_args.kwargs["order"] == msg["order"]


def test_an_order_message_is_kept_only_for_in_chat_businesses():
    msg = {"type": "order", "order": order(("geo", 2), ("tee-m", 1))}
    with patch("app.services.shop_settings.order_mode", return_value="chat"):
        assert webhook._order_body(T1, msg) == "Sent a cart: 3 items"
    with patch("app.services.shop_settings.order_mode", return_value="web"):
        assert webhook._order_body(T1, msg) == ""          # unchanged for everyone else: dropped, as today


# ── through the real webhook (the shop handler alone missed a type filter in front of it) ──

@pytest.mark.asyncio
async def test_a_cart_sent_from_whatsapp_reaches_the_shop_through_the_webhook():
    import time
    from unittest.mock import AsyncMock
    from test_webhook_bsuid import _db as hook_db, _payload, _post
    db = hook_db()
    order = {"catalog_id": "cat-1", "text": "",
             "product_items": [{"product_retailer_id": "geo", "quantity": 2, "item_price": 1, "currency": "INR"}]}
    msg = {"from": "919840012345", "id": "wamid.order1", "timestamp": str(int(time.time())), "type": "order",
           "order": order}
    with patch("app.services.shop_chat.handle", AsyncMock(return_value=True)) as handle, \
         patch("app.services.shop_settings.order_mode", return_value="chat"):
        await _post(db, _payload({"contacts": [{"profile": {"name": "Priya"}, "wa_id": "919840012345"}],
                                  "messages": [msg]}))
    assert handle.await_count == 1 and handle.await_args.kwargs["order"] == order


def _cart_message():
    import time
    order = {"catalog_id": "cat-1", "text": "",
             "product_items": [{"product_retailer_id": "geo", "quantity": 2, "item_price": 1, "currency": "INR"}]}
    msg = {"from": "919840012345", "id": f"wamid.order{time.time_ns()}", "timestamp": str(int(time.time())),
           "type": "order", "order": order}
    return {"contacts": [{"profile": {"name": "Priya"}, "wa_id": "919840012345"}], "messages": [msg]}


@pytest.mark.asyncio
async def test_on_web_link_a_cart_is_dropped_as_before_and_never_reaches_the_ai():
    from unittest.mock import AsyncMock
    from test_webhook_bsuid import _db as hook_db, _payload, _post
    db = hook_db()
    with patch("app.services.shop_chat.handle", AsyncMock(return_value=True)) as handle, \
         patch("app.services.shop_settings.order_mode", return_value="web"):
        tasks = await _post(db, _payload(_cart_message()))
    assert not handle.called and not tasks.add_task.called and db.rows("messages") == []


@pytest.mark.asyncio
async def test_a_cart_the_shop_fails_on_is_still_never_passed_to_the_ai():
    from unittest.mock import AsyncMock
    from test_webhook_bsuid import _db as hook_db, _payload, _post
    db = hook_db()
    with patch("app.services.shop_chat.handle", AsyncMock(side_effect=RuntimeError("boom"))), \
         patch("app.services.shop_settings.order_mode", return_value="chat"):
        tasks = await _post(db, _payload(_cart_message()))
    assert not tasks.add_task.called
