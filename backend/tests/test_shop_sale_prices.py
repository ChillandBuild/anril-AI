"""The shop shows and charges the one price (sale or batch % off), with the old price struck out
(docs/plans/offers.md D1, E)."""
from datetime import datetime, timedelta, timezone

import pytest

from app.services import deals, shop_cart, shop_catalog, shop_chat_menu, shop_orders
from tests.shop_fixture import SETTINGS, T1, add_item, add_variant, make_db

NOW = datetime.now(timezone.utc)


def add_sale(db, items, pct=20, ends_in=timedelta(days=2)):
    return db.add("sales", **{"tenant_id": T1, "name": "Diwali", "pct": pct, "item_ids": list(items),
                              "enabled": True, "starts_at": (NOW - timedelta(hours=1)).isoformat(),
                              "ends_at": (NOW + ends_in).isoformat()})


def add_batch(db, item, pct, variant=None):
    db.add("stock_batches", tenant_id=T1, catalog_item_id=item, variant_id=variant, quantity=5, discount_pct=pct,
           status="active", expiry_date=None, sell_first=False, place_id=None, batch_no="B1",
           created_at="2026-12-01T00:00:00+00:00", id=f"b-{item}")


@pytest.fixture
def db():
    d = make_db()
    add_item(d, "a", name="Silk saree", price=100000)
    add_item(d, "b", name="Cotton kurti", price=50000)
    return d


def test_list_shows_the_sale_price_and_the_old_price(db):
    s = add_sale(db, ["a"])
    rows = {r["id"]: r for r in shop_catalog.list_products(db, T1)["items"]}
    assert (rows["a"]["price_paise"], rows["a"]["was_paise"], rows["a"]["sale_ends_at"]) == (80000, 100000, s["ends_at"])
    assert (rows["b"]["price_paise"], rows["b"]["was_paise"], rows["b"]["sale_ends_at"]) == (50000, None, None)


def test_product_page_and_sizes_show_the_sale_price(db):
    add_variant(db, "v1", "a", size="L", price=120000)
    add_sale(db, ["a"], pct=25)
    p = shop_catalog.product_detail(db, T1, "a")
    assert (p["price_paise"], p["was_paise"]) == (75000, 100000)
    assert (p["options"][0]["price_paise"], p["options"][0]["was_paise"]) == (90000, 120000)
    assert p["sale_ends_at"]


def test_cart_and_order_lines_charge_the_sale_price(db):
    add_sale(db, ["a"])
    shop_cart.set_line(db, T1, "L1", "a", None, 2)
    view = shop_cart.view(db, T1, "L1", SETTINGS)
    assert (view["lines"][0]["unit_price_paise"], view["lines"][0]["was_paise"]) == (80000, 100000)
    assert shop_orders._goods(db, T1, "L1")[0]["unit_price_paise"] == 80000


def test_an_ended_sale_is_full_price_again(db):
    add_sale(db, ["a"], ends_in=timedelta(seconds=-1))
    rows = {r["id"]: r for r in shop_catalog.list_products(db, T1)["items"]}
    assert rows["a"]["was_paise"] is None


def test_shop_price_equals_the_chat_bill_price_for_a_batch_on_offer(db):
    """Before Offers the shop showed ₹1,000 while a chat bill took the batch's 10% off."""
    db.rows("catalog_items")[0]["tracks_batches"] = True
    add_batch(db, "a", 10)
    shop_cart.set_line(db, T1, "L1", "a", None, 1)
    shop_price = shop_orders._goods(db, T1, "L1")[0]["unit_price_paise"]
    [chat_line] = deals._resolve_lines(T1, [{"catalog_item_id": "a", "qty": 1}], db)
    assert shop_price == chat_line["unit_price_paise"] == 90000


def test_a_sale_reaches_the_chat_bill_too(db):
    add_sale(db, ["a"])
    [line] = deals._resolve_lines(T1, [{"catalog_item_id": "a", "qty": 1}], db)
    assert line["unit_price_paise"] == 80000
    [typed] = deals._resolve_lines(T1, [{"catalog_item_id": "a", "qty": 1, "unit_price_paise": 95000}], db)
    assert typed["unit_price_paise"] == 95000          # a price staff typed stays theirs


def test_sale_and_batch_never_stack(db):
    db.rows("catalog_items")[0]["tracks_batches"] = True
    add_batch(db, "a", 30)
    add_sale(db, ["a"], pct=20)
    [line] = deals._resolve_lines(T1, [{"catalog_item_id": "a", "qty": 1}], db)
    assert line["unit_price_paise"] == 70000
    rows = {r["id"]: r for r in shop_catalog.list_products(db, T1)["items"]}
    assert (rows["a"]["price_paise"], rows["a"]["was_paise"]) == (70000, 100000)


def test_chat_menu_lists_the_sale_price(db):
    add_sale(db, ["a"])
    rows = {r["id"]: r for r in shop_chat_menu._in_stock(db, T1)}
    assert rows["a"]["price_paise"] == 80000
