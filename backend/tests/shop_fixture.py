"""Shared setup for the public shop tests: a fake database with one live customer link."""
from unittest.mock import MagicMock

from tests.fake_supabase import FakeSupabase

T1, T2 = "tenant-1", "tenant-2"
TOKEN = "tok-live-" + "x" * 20
SETTINGS = {"enabled": True, "banner_url": None, "categories": ["Sarees"], "return_policy": "7 days",
            "delivery_charge_paise": 5000, "free_above_paise": None, "arrives_min_days": 3,
            "arrives_max_days": 5, "cod_enabled": True, "cod_charge_paise": 3000, "cod_max_paise": None}


def make_db() -> FakeSupabase:
    db = FakeSupabase()
    db.rows("leads").append({"id": "L1", "tenant_id": T1, "name": "Ann Lee", "phone": "+919000000001", "deleted_at": None})
    db.rows("shop_links").append({"id": "S1", "tenant_id": T1, "lead_id": "L1", "token": TOKEN,
                                  "expires_at": "2099-01-01T00:00:00+00:00"})
    storage = MagicMock()
    storage.from_.return_value.get_public_url.side_effect = lambda p: f"https://img/{p}"
    db.storage = storage
    return db


def add_item(db, iid, tenant=T1, name="Saree", price=100000, stock=None, low=None, status="ready",
             item_type="product", category=None, gst=5):
    db.rows("catalog_items").append({
        "id": iid, "tenant_id": tenant, "name": name, "price_paise": price, "stock_quantity": stock,
        "low_stock_at": low, "status": status, "item_type": item_type, "gst_rate": gst,
        "description": "d", "attributes": {"category": category} if category else {}})


def add_variant(db, vid, iid, tenant=T1, size="M", stock=5, price=None, sort=0):
    db.rows("catalog_item_variants").append({
        "id": vid, "tenant_id": tenant, "catalog_item_id": iid, "size": size, "colour": None,
        "stock_quantity": stock, "price_paise": price, "sort_order": sort})
