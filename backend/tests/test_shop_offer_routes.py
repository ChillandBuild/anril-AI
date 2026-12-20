"""Offers through the real public shop routes: the field names the shop pages read (frontend/lib/shopApi.ts
ProductCardData, ProductDetail, ProductOption, CartLine, Quote.coupon) come out of the HTTP API, not only the
services. The UI check fed these shapes into the page; this proves the server sends them."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import coupons, sales
from tests.shop_fixture import SETTINGS, T1, TOKEN, add_item, add_variant, make_db

NOW = datetime.now(timezone.utc)
ENDS = NOW + timedelta(hours=30)
BASE = f"/api/v1/public/shop/{TOKEN}"


@pytest.fixture
def shop():
    db = make_db()
    add_item(db, "a", name="Green Kanchi pattu saree", price=420000)
    add_variant(db, "v1", "a", size="Free", stock=5)
    add_item(db, "b", name="Cotton kurti", price=50000)                      # not on sale
    sales.save_sale(db, T1, {"name": "Diwali", "pct": 20, "item_ids": ["a"], "starts_at": (NOW - timedelta(days=1)).isoformat(),
                             "ends_at": ENDS.isoformat()}, "u1")
    coupons.save_coupon(db, T1, {"code": "DIWALI10", "kind": "pct", "value": 10,
                                 "starts_at": (NOW - timedelta(days=1)).isoformat(),
                                 "ends_at": (NOW + timedelta(days=2)).isoformat()}, "u1")
    with patch("app.routes.shop_public.get_supabase", return_value=db), \
            patch("app.routes.shop_public.get_shop_settings", return_value=dict(SETTINGS)), \
            patch("app.routes.shop_public.get_business_details", return_value={"legal_name": "Anril Silks"}), \
            patch("app.services.payment_razorpay.online_ready", return_value=True):
        yield TestClient(app)


def _same_moment(iso: str | None) -> bool:
    return iso is not None and abs(datetime.fromisoformat(iso.replace("Z", "+00:00")) - ENDS) < timedelta(seconds=1)


def test_product_list_and_page_carry_the_sale_price_the_was_price_and_the_end(shop):
    cards = {c["id"]: c for c in shop.get(BASE + "/products").json()["items"]}
    assert (cards["a"]["price_paise"], cards["a"]["was_paise"]) == (336000, 420000)
    assert _same_moment(cards["a"]["sale_ends_at"])
    assert cards["b"].get("was_paise") is None and cards["b"].get("sale_ends_at") is None
    page = shop.get(BASE + "/products/a").json()
    assert (page["price_paise"], page["was_paise"]) == (336000, 420000) and _same_moment(page["sale_ends_at"])
    assert (page["options"][0]["price_paise"], page["options"][0]["was_paise"]) == (336000, 420000)


def test_cart_line_and_checkout_quote_apply_the_code_on_top_of_the_sale_price(shop):
    view = shop.put(BASE + "/cart/lines", json={"item_id": "a", "variant_id": "v1", "qty": 1}).json()
    line = view["lines"][0]
    assert (line["unit_price_paise"], line["was_paise"]) == (336000, 420000) and _same_moment(line["sale_ends_at"])
    plain = shop.post(BASE + "/quote", json={"payment": "online"}).json()
    assert "coupon" not in plain or plain["coupon"] is None
    got = shop.post(BASE + "/quote", json={"payment": "online", "code": "diwali10"}).json()
    assert got["coupon"] == {"code": "DIWALI10", "ok": True, "discount_paise": 33600,
                             "message": "DIWALI10 applied: ₹336 off"}
    assert got["total_paise"] == plain["total_paise"] - 33600
    bad = shop.post(BASE + "/quote", json={"payment": "online", "code": "nope99"}).json()
    assert bad["coupon"] == {"code": "NOPE99", "ok": False, "discount_paise": 0, "message": "We couldn't find that code"}
    assert bad["total_paise"] == plain["total_paise"]
