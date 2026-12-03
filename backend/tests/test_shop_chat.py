"""WhatsApp shop, step 1 (Task 8): the chat side. A new customer's first message gets the welcome with
View catalogue link + My orders / Talk to us; an old "View catalogue" tap (or a short "show me kurtis") sends the personal shop link; "My orders"
lists the latest three; "Talk to us" hands the chat to staff; COD taps go to shop_cod. With the shop off,
everything but COD taps falls through to the AI."""
import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.routes import webhook
from app.services import shop_chat
from tests.fake_supabase import FakeSupabase

T, LEAD, PHONE = "t1", "lead-1", "+919840012345"
ON = {"enabled": True, "banner_url": "https://img.example/banner.jpg"}


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def db():
    db = FakeSupabase()
    db.rows("leads").append({"id": LEAD, "tenant_id": T, "name": "Priya S", "phone": PHONE, "deleted_at": None})
    return db


@pytest.fixture
def sent():
    buttons = AsyncMock(return_value={"messages": [{"id": "wamid.b"}]})
    url = AsyncMock(return_value={"messages": [{"id": "wamid.u"}]})
    text = AsyncMock(return_value="wamid.t")
    with patch("app.services.meta_cloud.send_interactive_buttons", buttons), \
         patch("app.services.meta_cloud.send_cta_url_message", url), \
         patch("app.services.ai_reply.send_whatsapp", text), \
         patch.object(shop_chat, "_shop_name", return_value="Meera Threads"), \
         patch.object(shop_chat.shop_links, "issue_token", return_value="tok123"), \
         patch.object(shop_chat, "_automatic_allowed", return_value=True), \
         patch.dict("os.environ", {"FRONTEND_URL": "https://shop.example"}):
        yield {"buttons": buttons, "url": url, "text": text}


def _handle(db, payload="", text="", first=False, settings=ON):
    with patch.object(shop_chat, "get_shop_settings", return_value=dict(settings)):
        return run(shop_chat.handle(db, T, LEAD, PHONE, payload, text, first))


def test_first_message_sends_catalogue_link_then_two_buttons(db, sent):
    """WhatsApp allows one link button per message, never next to reply buttons: the banner and the
    View catalogue link go first (it opens the shop in one tap), then My orders / Talk to us."""
    assert _handle(db, text="Hi", first=True) is True
    link = sent["url"].await_args.kwargs
    assert (link["body_text"], link["button_text"], link["button_url"]) == (
        "Welcome to Meera Threads, Priya! Tap below to see our collection.",
        "View catalogue", "https://shop.example/shop/tok123")
    assert link["header_image_url"] == "https://img.example/banner.jpg"
    args, kwargs = sent["buttons"].await_args
    assert args[1] == "Need something else?"
    assert [(b["id"], b["title"]) for b in args[2]] == [("shop:orders", "My orders"), ("shop:talk", "Talk to us")]
    assert not kwargs.get("header_image_url")
    assert [m["meta_message_id"] for m in db.rows("messages")[-2:]] == ["wamid.u", "wamid.b"]   # both in the chat


def test_no_banner_sends_the_link_without_a_picture(db, sent):
    assert _handle(db, text="Hi", first=True, settings={**ON, "banner_url": None}) is True
    assert sent["url"].await_args.kwargs["header_image_url"] is None


def test_buttons_failing_after_the_link_still_counts_as_answered(db, sent):
    sent["buttons"].side_effect = RuntimeError("meta down")
    assert _handle(db, text="Hi", first=True) is True       # the shop link went: the AI must not answer too


def test_first_message_shop_off_falls_through(db, sent):
    assert _handle(db, text="Hi", first=True, settings={"enabled": False}) is False
    sent["buttons"].assert_not_awaited()


def test_later_message_is_left_to_the_ai(db, sent):
    assert _handle(db, text="Do you have this in blue?", first=False) is False


def test_view_catalogue_sends_open_shop_link(db, sent):
    assert _handle(db, payload="shop:catalogue") is True
    kwargs = sent["url"].await_args.kwargs
    assert (kwargs["body_text"], kwargs["button_text"], kwargs["button_url"]) == (
        "Here's our shop", "Open shop", "https://shop.example/shop/tok123")


def test_short_shop_words_send_the_welcome_menu(db, sent):
    """"products" / "catalogue" get the same welcome: the View catalogue link, then the two buttons."""
    assert _handle(db, text="send your new collection") is True
    assert sent["url"].await_args.kwargs["button_text"] == "View catalogue"
    sent["buttons"].assert_awaited_once()


EVERY_HI = {**ON, "welcome_on": "every_hi"}


@pytest.mark.parametrize("text", ["Hi", "hii", "Hello!", "hey", "Hai", "hi there", "Good morning", "vanakkam"])
def test_every_hi_setting_welcomes_returning_customers(db, sent, text):
    assert _handle(db, text=text, settings=EVERY_HI) is True
    sent["buttons"].assert_awaited_once()


@pytest.mark.parametrize("text", ["hi, is the red kurti in L?", "hello what are your timings", "thanks"])
def test_every_hi_leaves_real_messages_to_the_ai(db, sent, text):
    assert _handle(db, text=text, settings=EVERY_HI) is False


def test_first_message_only_is_the_default(db, sent):
    assert _handle(db, text="Hi") is False                                  # returning customer, default setting
    assert _handle(db, text="Hi", settings={**ON, "welcome_on": "first_message"}) is False
    sent["buttons"].assert_not_awaited()


def test_wants_shop_short_messages_only():
    assert shop_chat.wants_shop("Catalogue") is True
    assert shop_chat.wants_shop("catalogue?") is True
    assert shop_chat.wants_shop("pls send catalog") is True
    assert shop_chat.wants_shop("new arrivals") is True
    assert shop_chat.wants_shop("do you have a red kurti in L size for my sister's wedding next week") is False
    assert shop_chat.wants_shop("hello") is False


@pytest.mark.parametrize("text", ["products", "Products", "show products", "show me your products",
                                  "do you have any products", "send products pls"])
def test_products_opens_the_shop(text):
    assert shop_chat.wants_shop(text) is True


@pytest.mark.parametrize("text", ["products price?", "is this product available", "where can I buy your products"])
def test_products_questions_stay_with_the_ai(text):
    assert shop_chat.wants_shop(text) is False


@pytest.mark.parametrize("question", ["shop timings?", "is the shop open today", "where is your shop",
                                      "Workshop dates?", "show me the price", "cash collection available?",
                                      "shop address pls", "show me kurtis", "when is the new collection coming?"])
def test_real_questions_are_left_to_the_ai(question):
    assert shop_chat.wants_shop(question) is False


def test_my_orders_lists_latest_three(db, sent):
    for n, day in ((1041, "01"), (1042, "02"), (1043, "03"), (1044, "04")):
        db.rows("deals").append({"id": f"d{n}", "tenant_id": T, "lead_id": LEAD, "deal_number": n, "stage": "won",
                                 "total_paise": 109900, "delivery_status": "working", "shop_payment": "online",
                                 "bill_token": f"bt{n}", "created_at": f"2026-11-{day}T10:00:00+00:00"})
        db.rows("deal_items").append({"id": f"i{n}", "tenant_id": T, "deal_id": f"d{n}", "name": "Red cotton kurti", "qty": 1})
        db.rows("deal_items").append({"id": f"c{n}", "tenant_id": T, "deal_id": f"d{n}", "name": "Delivery", "qty": 1})
    assert _handle(db, payload="shop:orders") is True
    kwargs = sent["url"].await_args.kwargs
    assert kwargs["body_text"].splitlines() == [
        "Your orders:",
        "D-1044 · Red cotton kurti · Paid · ₹1,099",
        "D-1043 · Red cotton kurti · Paid · ₹1,099",
        "D-1042 · Red cotton kurti · Paid · ₹1,099",
    ]
    assert (kwargs["button_text"], kwargs["button_url"]) == ("View order", "https://shop.example/bill/bt1044")


def test_typed_my_orders_works_too(db, sent):
    assert _handle(db, text="  My Orders ") is True


def test_my_orders_none_offers_shop(db, sent):
    assert _handle(db, payload="shop:orders") is True
    kwargs = sent["url"].await_args.kwargs
    assert (kwargs["body_text"], kwargs["button_text"]) == ("You have no orders yet.", "Open shop")


def test_talk_opens_handover(db, sent):
    with patch("app.services.ai_reply._trigger_chat_escalation") as escalate:
        assert _handle(db, payload="shop:talk") is True
    escalate.assert_called_once_with(lead_id=LEAD, reason="Customer tapped Talk to us", tenant_id=T,
                                     assigned_to=None, db=db)
    assert sent["text"].await_args.args[1] == "Someone from Meera Threads will reply here soon."


def test_cod_payload_routed(db, sent):
    with patch.object(shop_chat.shop_cod, "handle_button", AsyncMock(return_value=True)) as tap:
        assert _handle(db, payload="cod_yes:d1", settings={"enabled": False}) is True   # works even with the shop off
    tap.assert_awaited_once_with(db, T, PHONE, "cod_yes:d1")


def test_welcome_send_failure_falls_back_to_the_ai(db, sent):
    sent["url"].side_effect = RuntimeError("meta down")
    assert _handle(db, text="Hi", first=True) is False
    sent["buttons"].assert_not_awaited()


def test_automatic_replies_respect_auto_reply_off_and_takeover(db, sent):
    with patch.object(shop_chat, "_automatic_allowed", return_value=False):
        assert _handle(db, text="Hi", first=True) is False
        assert _handle(db, text="catalogue") is False
        assert _handle(db, text="my orders") is False
        assert _handle(db, payload="shop:catalogue") is True     # a tap is the customer asking: still answered
    sent["buttons"].assert_not_awaited()
    assert sent["url"].await_count == 1                          # only the tap's link


def test_automatic_allowed_checks_ai_flag_and_suppliers(db):
    with patch("app.services.automation_guards.ai_replies_allowed_for_lead", return_value=True), \
         patch("app.services.purchases.supplier_by_phone", return_value=None):
        assert shop_chat._automatic_allowed(db, T, LEAD, PHONE) is True
        db.rows("leads")[0]["ai_enabled"] = False
        assert shop_chat._automatic_allowed(db, T, LEAD, PHONE) is False
        db.rows("leads")[0]["ai_enabled"] = True
    with patch("app.services.automation_guards.ai_replies_allowed_for_lead", return_value=False):
        assert shop_chat._automatic_allowed(db, T, LEAD, PHONE) is False
    with patch("app.services.automation_guards.ai_replies_allowed_for_lead", return_value=True), \
         patch("app.services.purchases.supplier_by_phone", return_value={"id": "s1"}):
        assert shop_chat._automatic_allowed(db, T, LEAD, PHONE) is False


def test_my_orders_caps_long_item_names(db, sent):
    db.rows("deals").append({"id": "d1", "tenant_id": T, "lead_id": LEAD, "deal_number": 1, "stage": "won",
                             "total_paise": 100, "delivery_status": "working", "shop_payment": "online",
                             "bill_token": "bt1", "created_at": "2026-11-01T10:00:00+00:00"})
    for n in range(12):
        db.rows("deal_items").append({"id": f"i{n}", "tenant_id": T, "deal_id": "d1",
                                      "name": f"Hand-block printed kurti {n}", "qty": 1})
    assert _handle(db, payload="shop:orders") is True
    line = sent["url"].await_args.kwargs["body_text"].splitlines()[1]
    assert "…" in line and len(line) < 100


def test_failure_leaves_message_to_the_ai(db, sent):
    with patch.object(shop_chat, "get_shop_settings", side_effect=RuntimeError("db down")):
        assert run(shop_chat.handle(db, T, LEAD, PHONE, "", "Hi", True)) is False


def test_webhook_hook_never_takes_voice_notes_or_photos(db):
    with patch.object(shop_chat, "handle", AsyncMock(return_value=True)) as handle:
        for kind in ("audio", "image", "document", "video", "sticker", "location"):
            assert run(webhook._handle_shop_message(db, T, LEAD, PHONE, kind, {}, "", True)) is False
    handle.assert_not_awaited()


def test_webhook_hook_ignores_other_buttons(db):
    msg = {"interactive": {"button_reply": {"id": "bk_yes:b1"}}}
    with patch.object(shop_chat, "handle", AsyncMock(return_value=True)) as handle:
        assert run(webhook._handle_shop_message(db, T, LEAD, PHONE, "interactive", msg, "", False)) is False
    handle.assert_not_awaited()


def test_webhook_hook_passes_shop_taps_and_text(db):
    msg = {"interactive": {"button_reply": {"id": "shop:orders"}}}
    with patch.object(shop_chat, "handle", AsyncMock(return_value=True)) as handle:
        assert run(webhook._handle_shop_message(db, T, LEAD, PHONE, "interactive", msg, "", False)) is True
        assert run(webhook._handle_shop_message(db, T, LEAD, PHONE, "text", {}, "Hi", True)) is True
    assert handle.await_args_list[0].args[4:] == ("shop:orders", "", False)
    assert handle.await_args_list[1].args[4:] == ("", "Hi", True)


def test_header_image_is_sent_when_given():
    resp = MagicMock(is_success=True, json=lambda: {"messages": [{"id": "w"}]})
    post = AsyncMock(return_value=resp)
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=MagicMock(post=post))
    client.__aexit__ = AsyncMock(return_value=False)
    from app.services import meta_cloud
    with patch.object(meta_cloud, "guard_whatsapp_recipient", AsyncMock()), \
         patch.object(meta_cloud, "_creds", return_value=("pid", "tok")), \
         patch.object(meta_cloud.httpx, "AsyncClient", return_value=client):
        run(meta_cloud.send_interactive_buttons(PHONE, "Hi", [{"id": "a", "title": "A"}], tenant_id=T,
                                                header_image_url="https://img.example/b.jpg"))
        sent = post.await_args.kwargs["json"]["interactive"]
        assert sent["header"] == {"type": "image", "image": {"link": "https://img.example/b.jpg"}}
        run(meta_cloud.send_interactive_buttons(PHONE, "Hi", [{"id": "a", "title": "A"}], tenant_id=T))
        assert "header" not in post.await_args.kwargs["json"]["interactive"]


def test_cta_url_header_image_is_sent_when_given():
    resp = MagicMock(is_success=True, json=lambda: {"messages": [{"id": "w"}]})
    post = AsyncMock(return_value=resp)
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=MagicMock(post=post))
    client.__aexit__ = AsyncMock(return_value=False)
    from app.services import meta_cloud
    with patch.object(meta_cloud, "guard_whatsapp_recipient", AsyncMock()),          patch.object(meta_cloud, "_creds", return_value=("pid", "tok")),          patch.object(meta_cloud.httpx, "AsyncClient", return_value=client):
        run(meta_cloud.send_cta_url_message(PHONE, "Hi", "View catalogue", "https://s.example/shop/t", tenant_id=T,
                                            header_image_url="https://img.example/b.jpg"))
        sent = post.await_args.kwargs["json"]["interactive"]
        assert sent["header"] == {"type": "image", "image": {"link": "https://img.example/b.jpg"}}
        run(meta_cloud.send_cta_url_message(PHONE, "Hi", "View catalogue", "https://s.example/shop/t", tenant_id=T))
        assert "header" not in post.await_args.kwargs["json"]["interactive"]
