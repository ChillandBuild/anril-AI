"""The AI tells the sale price with the old one struck out, never bargains on a sale item, and its price
guard knows sale prices (docs/plans/offers.md D1)."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.services import ai_reply, deal_actions, deal_turn
from tests.fake_supabase import FakeSupabase

T = "aaaaaaaa-0000-0000-0000-000000000001"
GOWN = "cccccccc-0000-0000-0000-000000000001"
ENDS = "2026-11-02T18:29:00+00:00"   # Mon 2 Nov, 11:59 pm India time
SALE = {"id": "s1", "name": "Diwali", "pct": 20, "ends_at": ENDS}


def _row(**extra):
    return {"id": GOWN, "name": "Party wear gown", "item_type": "product", "price_paise": 420000,
            "stock_quantity": 2, **extra}


def test_the_ai_sees_the_sale_price_with_the_old_price_struck_out():
    text = ai_reply.catalog_prompt([_row(sales={GOWN: SALE})], "", {"can_recommend": True})[0]
    assert "ON OFFER NOW: 20% off, ₹3,360" in text
    assert "Diwali till Mon 2 Nov" in text and "~₹4,200~ ₹3,360" in text
    assert "NO DISCOUNT" in text                       # no extra bargain on a sale item


def test_a_sale_item_gets_no_bargain_even_with_a_discount_limit():
    text = ai_reply.catalog_prompt([_row(sales={GOWN: SALE}, ai_max_discount_pct=10)], "", {"can_recommend": True})[0]
    assert "up to 10% off" not in text and "NO DISCOUNT" in text


def test_a_bigger_batch_percent_wins_over_the_sale():
    text = ai_reply.catalog_prompt([_row(sales={GOWN: SALE}, offers={GOWN: 30})], "", {"can_recommend": True})[0]
    assert "ON OFFER NOW: 30% off, ₹2,940" in text and "Diwali" not in text


def _ctx(**item):
    catalog = {GOWN: {"id": GOWN, "name": "Party wear gown", "price_paise": 420000, "stock_quantity": None, **item}}
    return SimpleNamespace(catalog=catalog)


def test_send_quote_refuses_a_bargain_on_a_sale_item():
    lines, problem = deal_actions._quote_lines(_ctx(sales={GOWN: SALE}, ai_max_discount_pct=10),
                                               {"item_ids": [GOWN], "discount_pct": 5})
    assert lines == [] and problem == ("send_quote refused: Party wear gown is on sale at ₹3,360. "
                                       "Quote the sale price, no extra discount.")
    lines, problem = deal_actions._quote_lines(_ctx(sales={GOWN: SALE}), {"item_ids": [GOWN]})
    assert problem is None and "unit_price_paise" not in lines[0]   # the bill takes the sale price itself


def test_a_bargain_on_a_batch_offer_never_stacks():
    ctx = _ctx(offers={GOWN: 10}, ai_max_discount_pct=15)
    lines, _ = deal_actions._quote_lines(ctx, {"item_ids": [GOWN], "discount_pct": 5})
    assert lines[0]["unit_price_paise"] == 378000          # the batch's 10% beats the asked 5%
    lines, _ = deal_actions._quote_lines(ctx, {"item_ids": [GOWN], "discount_pct": 15})
    assert lines[0]["unit_price_paise"] == 357000


def test_the_price_guard_knows_sale_prices():
    db = FakeSupabase()
    db.add("catalog_items", id=GOWN, tenant_id=T, name="Gown", price_paise=420000, status="ready")
    now = datetime.now(timezone.utc)
    db.add("sales", **{"tenant_id": T, "name": "Diwali", "pct": 20, "item_ids": [GOWN], "enabled": True,
                       "starts_at": (now - timedelta(hours=1)).isoformat(),
                       "ends_at": (now + timedelta(days=1)).isoformat()})
    known = deal_turn._known_prices(db, T, "L1")
    assert 3360 in known and 4200 in known and 6720 in known    # 2 × ₹3,360
