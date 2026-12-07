"""What the customer sees in the shop: Ready products, their photos, sizes and stock left."""
from app.services.shop_settings import ShopError  # noqa: F401  (re-exported for callers)

_MAX_ITEMS = 1000
_PAGE_MAX = 50
_BUCKET = "catalog-media"
_ITEM_COLS = "id, name, description, price_paise, stock_quantity, low_stock_at, gst_rate, attributes"


def _ready_products(db, tenant_id: str) -> list[dict]:
    return (db.table("catalog_items").select(_ITEM_COLS)
            .eq("tenant_id", tenant_id).eq("status", "ready").eq("item_type", "product")
            .order("name").limit(_MAX_ITEMS).execute().data or [])


def ready_item(db, tenant_id: str, item_id: str) -> dict | None:
    rows = (db.table("catalog_items").select(_ITEM_COLS)
            .eq("id", item_id).eq("tenant_id", tenant_id).eq("status", "ready").eq("item_type", "product")
            .limit(1).execute().data or [])
    return rows[0] if rows else None


def variants_of(db, tenant_id: str, item_ids: list[str]) -> dict[str, list[dict]]:
    if not item_ids:
        return {}
    rows = (db.table("catalog_item_variants")
            .select("id, catalog_item_id, size, colour, stock_quantity, price_paise, sort_order")
            .eq("tenant_id", tenant_id).in_("catalog_item_id", item_ids).order("sort_order").execute().data or [])
    out: dict[str, list[dict]] = {}
    for v in rows:
        out.setdefault(v["catalog_item_id"], []).append(v)
    return out


def photos_of(db, tenant_id: str, item_ids: list[str], per_item: int = 10) -> dict[str, list[str]]:
    if not item_ids:
        return {}
    rows = (db.table("catalog_media").select("catalog_item_id, storage_path, sort_order")
            .eq("tenant_id", tenant_id).in_("catalog_item_id", item_ids).order("sort_order").execute().data or [])
    bucket = db.storage.from_(_BUCKET)
    out: dict[str, list[str]] = {}
    for m in rows:
        urls = out.setdefault(m["catalog_item_id"], [])
        if len(urls) < per_item:
            urls.append(bucket.get_public_url(m["storage_path"]))
    return out


def _unit_price(item: dict, variant: dict | None) -> int:
    if variant and variant.get("price_paise") is not None:
        return int(variant["price_paise"])
    return int(item.get("price_paise") or 0)


def _holds(db, tenant_id: str) -> dict[tuple, int]:
    """Confirmed-COD units per (item, variant), in two queries for the whole list."""
    deals = (db.table("deals").select("id, cod_confirmed_at").eq("tenant_id", tenant_id)
             .eq("shop_payment", "cod").eq("stage", "awaiting_payment").execute().data or [])
    ids = [d["id"] for d in deals if d.get("cod_confirmed_at")]
    held: dict[tuple, int] = {}
    if ids:
        rows = (db.table("deal_items").select("catalog_item_id, variant_id, qty")
                .in_("deal_id", ids).execute().data or [])
        for r in rows:
            key = (r.get("catalog_item_id"), r.get("variant_id") or None)
            held[key] = held.get(key, 0) + int(r.get("qty") or 0)
    return held


def _stock_view(item: dict, variants: list[dict], holds: dict[tuple, int]) -> tuple[int | None, bool]:
    """(units left if tracked else None, sold out). A size with no stock number means untracked."""
    if variants:
        if any(v.get("stock_quantity") is None for v in variants):
            return None, False
        left = sum(max(int(v["stock_quantity"]) - holds.get((item["id"], v["id"]), 0), 0) for v in variants)
        return left, left <= 0
    stock = item.get("stock_quantity")
    if stock is None:
        return None, False
    held = sum(q for (iid, _), q in holds.items() if iid == item["id"])
    left = max(int(stock) - held, 0)
    return left, left <= 0


def _low_left(left: int | None, low_stock_at) -> int | None:
    """Units left to show as "Only N left": stock tracked, not sold out, and at or under the item's low_stock_at."""
    if left is None or left <= 0 or low_stock_at is None:
        return None
    return left if left <= int(low_stock_at) else None


def list_products(db, tenant_id: str, *, q: str = "", category: str | None = None,
                  offset: int = 0, limit: int = 20) -> dict:
    items = _ready_products(db, tenant_id)
    needle = (q or "").strip().lower()
    if needle:
        items = [i for i in items if needle in str(i.get("name") or "").lower()]
    if category:
        items = [i for i in items if str((i.get("attributes") or {}).get("category") or "") == category]
    variants = variants_of(db, tenant_id, [i["id"] for i in items])
    holds = _holds(db, tenant_id)
    rows = []
    for i in items:
        vs = variants.get(i["id"], [])
        left, sold_out = _stock_view(i, vs, holds)
        prices = [_unit_price(i, v) for v in vs] or [_unit_price(i, None)]
        rows.append({"id": i["id"], "name": i["name"], "price_paise": min(prices),
                     "left": None if sold_out else _low_left(left, i.get("low_stock_at")), "sold_out": sold_out})
    rows.sort(key=lambda r: r["sold_out"])  # stable: in stock first, name order kept
    offset = max(int(offset), 0)
    limit = min(max(int(limit), 1), _PAGE_MAX)
    page = rows[offset:offset + limit]
    photos = photos_of(db, tenant_id, [r["id"] for r in page], per_item=1)
    for r in page:
        r["photo_url"] = (photos.get(r["id"]) or [None])[0]
    nxt = offset + limit
    return {"items": page, "next_offset": nxt if nxt < len(rows) else None}


def held_qty(db, tenant_id: str, item_id: str, variant_id: str | None) -> int:
    """Units promised to confirmed cash-on-delivery orders that are not yet paid/shipped."""
    deals = (db.table("deals").select("id, cod_confirmed_at").eq("tenant_id", tenant_id)
             .eq("shop_payment", "cod").eq("stage", "awaiting_payment").execute().data or [])
    ids = [d["id"] for d in deals if d.get("cod_confirmed_at")]
    if not ids:
        return 0
    query = db.table("deal_items").select("qty").eq("catalog_item_id", item_id).in_("deal_id", ids)
    if variant_id:
        query = query.eq("variant_id", variant_id)
    return sum(int(r.get("qty") or 0) for r in query.execute().data or [])


def available(db, tenant_id: str, item_id: str, variant_id: str | None) -> int | None:
    """Stock minus confirmed-COD holds; None when stock is not tracked."""
    if variant_id:
        rows = (db.table("catalog_item_variants").select("stock_quantity").eq("id", variant_id)
                .eq("catalog_item_id", item_id).eq("tenant_id", tenant_id).limit(1).execute().data or [])
    else:
        rows = (db.table("catalog_items").select("stock_quantity").eq("id", item_id)
                .eq("tenant_id", tenant_id).limit(1).execute().data or [])
    if not rows or rows[0].get("stock_quantity") is None:
        return None
    return max(int(rows[0]["stock_quantity"]) - held_qty(db, tenant_id, item_id, variant_id), 0)


def product_detail(db, tenant_id: str, item_id: str) -> dict | None:
    item = ready_item(db, tenant_id, item_id)
    if not item:
        return None
    vs = variants_of(db, tenant_id, [item_id]).get(item_id, [])
    low = item.get("low_stock_at")
    options = []
    for v in vs:
        avail = available(db, tenant_id, item_id, v["id"])
        options.append({"variant_id": v["id"], "size": v.get("size"), "colour": v.get("colour"),
                        "price_paise": _unit_price(item, v), "available": avail, "left": _low_left(avail, low)})
    whole = None if vs else available(db, tenant_id, item_id, None)
    return {
        "id": item["id"], "name": item["name"], "description": item.get("description"),
        "photos": photos_of(db, tenant_id, [item_id]).get(item_id, []),
        "price_paise": int(item.get("price_paise") or 0), "gst_rate": float(item.get("gst_rate") or 0),
        # "left" uses the same rule as the shop list card, so the card and the page agree.
        "options": options, "available": whole, "left": None if vs else _low_left(whole, low),
    }
