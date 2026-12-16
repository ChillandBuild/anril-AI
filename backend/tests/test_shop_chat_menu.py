"""Part 2, steps 2-3: ordering inside the chat for a business the Anril team moved to In chat.
View catalogue opens WhatsApp lists (categories, then items, 9 + More), an item asks its size and how many,
the cart lives in shop_carts, and a typed item name is found without the AI while the customer is browsing."""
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
ON = {"enabled": True, "banner_url": None, "categories": ["Notebooks", "Stationery"], "delivery_charge_paise": 4000,
      "free_above_paise": None, "cod_enabled": True, "cod_charge_paise": 0, "cod_max_paise": None}


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def db():
    db = make_db()
    for n in range(1, 9):
        add_item(db, f"nb{n}", name=f"Notebook {n:02d}", price=6000, stock=20, category="Notebooks")
    add_item(db, "geo", name="Geometry box", price=8000, stock=2, category="Stationery")
    add_item(db, "pen", name="Gel pen", price=1000, stock=0, category="Stationery")        # sold out
    add_item(db, "tee", name="School T-shirt", price=25000, category="Stationery")
    add_variant(db, "tee-s", "tee", size="S", stock=0, sort=0)
    add_variant(db, "tee-m", "tee", size="M", stock=4, sort=1)
    add_item(db, "x1", tenant=T2, name="Other shop's notebook", price=100, stock=5)
    return db


@pytest.fixture
def sent():
    lists = AsyncMock(return_value={"messages": [{"id": "wamid.l"}]})
    buttons = AsyncMock(return_value={"messages": [{"id": "wamid.b"}]})
    url = AsyncMock(return_value={"messages": [{"id": "wamid.u"}]})
    text = AsyncMock(return_value="wamid.t")
    with patch("app.services.meta_cloud.send_list_message", lists), \
         patch("app.services.meta_cloud.send_interactive_buttons", buttons), \
         patch("app.services.meta_cloud.send_cta_url_message", url), \
         patch("app.services.ai_reply.send_whatsapp", text), \
         patch.object(shop_chat, "_shop_name", return_value="Meena Books"), \
         patch.object(shop_chat.shop_links, "issue_token", return_value="tok123"), \
         patch.object(shop_chat, "_automatic_allowed", return_value=True), \
         patch.object(shop_chat_menu.meta_catalog, "connection", return_value=None):
        yield {"list": lists, "buttons": buttons, "url": url, "text": text}


def tap(db, payload="", text="", mode="chat"):
    with patch.object(shop_chat, "get_shop_settings", return_value=dict(ON)), \
         patch("app.services.shop_settings.order_mode", return_value=mode):
        return run(shop_chat.handle(db, T1, LEAD, PHONE, payload, text, False))


def rows(sent) -> list[dict]:
    return [r for s in sent["list"].call_args.args[3] for r in s["rows"]]


def titles(sent) -> list[str]:
    return [r["title"] for r in rows(sent)]


def last_words(sent) -> str:
    """The body of the newest message, whichever kind it was."""
    calls = [(c, m) for m in ("list", "buttons", "text") for c in sent[m].call_args_list]
    return calls[-1][0].args[1] if calls else ""


def test_view_catalogue_on_in_chat_opens_the_categories_not_a_link(db, sent):
    assert tap(db, "shop:catalogue") is True
    assert titles(sent) == ["Notebooks", "Stationery"] and not sent["url"].called


def test_on_web_link_view_catalogue_still_sends_the_link(db, sent):
    assert tap(db, "shop:catalogue", mode="web") is True
    assert sent["url"].called and not sent["list"].called


def test_a_category_shows_nine_items_then_more(db, sent):
    for n in range(9, 12):
        add_item(db, f"nb{n}", name=f"Notebook {n:02d}", price=6000, stock=20, category="Notebooks")
    tap(db, "shop:cat:Notebooks")
    assert len(rows(sent)) == 10 and titles(sent)[:2] == ["Notebook 01", "Notebook 02"] and titles(sent)[-1] == "More"
    tap(db, rows(sent)[-1]["id"])
    assert titles(sent) == ["Notebook 10", "Notebook 11"]


def test_an_item_asks_how_many_up_to_the_stock_left_then_adds_it(db, sent):
    tap(db, "shop:item:geo")
    assert titles(sent) == ["1", "2"]
    tap(db, rows(sent)[1]["id"])
    assert shop_cart.get_lines(db, T1, LEAD) == [{"item_id": "geo", "variant_id": None, "qty": 2}]
    assert "2 × Geometry box" in last_words(sent) and "₹160" in last_words(sent)
    assert [b["title"] for b in sent["buttons"].call_args.args[2]] == ["Order", "Add more", "View cart"]


def test_an_item_with_sizes_asks_the_size_first_and_hides_sold_out_sizes(db, sent):
    tap(db, "shop:item:tee")
    assert titles(sent) == ["M"]
    tap(db, rows(sent)[0]["id"])
    assert titles(sent) == ["1", "2", "3", "4"]
    tap(db, rows(sent)[0]["id"])
    assert shop_cart.get_lines(db, T1, LEAD) == [{"item_id": "tee", "variant_id": "tee-m", "qty": 1}]


def test_another_businesss_item_is_refused(db, sent):
    assert tap(db, "shop:item:x1") is True
    assert "not available" in last_words(sent) and shop_cart.get_lines(db, T1, LEAD) == []
    tap(db, "shop:qty:x1:-:1")
    assert shop_cart.get_lines(db, T1, LEAD) == []


def test_a_sold_out_item_is_not_listed(db, sent):
    tap(db, "shop:cat:Stationery")
    assert "Gel pen" not in titles(sent) and "Geometry box" in titles(sent)


def test_changing_the_cart_can_remove_a_line(db, sent):
    tap(db, "shop:qty:geo:-:1")
    tap(db, "shop:qty:nb1:-:3")
    tap(db, "shop:edit")
    assert titles(sent) == ["Geometry box", "Notebook 01"]
    tap(db, rows(sent)[0]["id"])
    assert titles(sent)[0] == "Remove"
    tap(db, rows(sent)[0]["id"])
    assert shop_cart.get_lines(db, T1, LEAD) == [{"item_id": "nb1", "variant_id": None, "qty": 3}]


def test_typing_an_item_name_while_browsing_finds_it_without_the_ai(db, sent):
    tap(db, "shop:catalogue")
    assert tap(db, text="geometry") is True
    assert titles(sent) == ["1", "2"]                     # one match: straight to how many
    assert tap(db, text="notebook 0") is True
    assert titles(sent) == [f"Notebook {n:02d}" for n in range(1, 9)]      # 8 matches: one page, no More


def test_a_question_while_browsing_goes_to_the_normal_reply(db, sent):
    tap(db, "shop:catalogue")
    assert tap(db, text="do you deliver on sunday?") is False


def test_an_item_name_typed_without_browsing_goes_to_the_normal_reply(db, sent):
    assert tap(db, text="geometry") is False


def test_a_list_tap_reaches_the_shop_and_other_list_taps_are_left_alone(db):
    handle = AsyncMock(return_value=True)
    msg = {"interactive": {"type": "list_reply", "list_reply": {"id": "shop:item:geo", "title": "Geometry box"}}}
    other = {"interactive": {"type": "list_reply", "list_reply": {"id": "line:2", "title": "Sales"}}}
    with patch.object(shop_chat, "handle", handle):
        assert run(webhook._handle_shop_message(db, T1, LEAD, PHONE, "interactive", msg, "Geometry box", False)) is True
        assert handle.call_args.args[4] == "shop:item:geo"
        assert run(webhook._handle_shop_message(db, T1, LEAD, PHONE, "interactive", other, "Sales", False)) is False


@pytest.mark.parametrize("said", ["ok", "no", "hi", "2", "not now", "yes please"])
def test_everyday_words_while_browsing_go_to_the_normal_reply(db, sent, said):
    tap(db, "shop:catalogue")
    assert tap(db, text=said) is False


def test_talk_to_us_ends_browsing_so_typing_reaches_the_staff(db, sent):
    tap(db, "shop:catalogue")
    with patch("app.services.ai_reply._trigger_chat_escalation"):
        tap(db, "shop:talk")
    assert tap(db, text="geometry") is False


@pytest.mark.parametrize("said", ["ok", "wait", "cancel", "call me please"])
def test_everyday_words_while_waiting_for_the_address_go_to_the_normal_reply(db, sent, said):
    tap(db, "shop:qty:geo:-:1")
    tap(db, "shop:order")
    assert "pincode" in last_words(sent)
    assert tap(db, text=said) is False


def test_my_orders_with_none_offers_the_catalogue_not_the_web_link(db, sent):
    assert tap(db, "shop:orders") is True
    assert not sent["url"].called
    assert [b["title"] for b in sent["buttons"].call_args.args[2]] == ["View catalogue"]


def test_a_reorder_note_in_chat_mode_offers_the_catalogue_not_the_web_link(db, sent):
    from app.services import shop_cod
    with patch("app.services.shop_settings.order_mode", return_value="chat"):
        run(shop_cod._send_reorder(db, T1, {"id": LEAD}, PHONE, "Order D-1 is cancelled. Tap below to order again."))
    assert not sent["url"].called
    assert [b["id"] for b in sent["buttons"].call_args.args[2]] == ["shop:catalogue"]
