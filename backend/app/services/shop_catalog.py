"""What the customer sees in the shop: Ready products, their photos, sizes and stock left."""
from app.services import pricing
from app.services.shop_settings import ShopError  # noqa: F401  (re-exported for callers)

_MAX_ITEMS = 1000
_PAGE_MAX = 50
_BUCKET = "catalog-media"

_ITEM_COLS = "id, name, description, price_paise, stock_quantity, low_stock_at, gst_rate, attributes, tracks_batches"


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


def offers(db, tenant_id: str, item_ids) -> pricing.Offers:
    """The live sales and batch % offs for these items, read once per request (services/pricing.py)."""
    return pricing.offers_for(db, tenant_id, item_ids)


def price(db, tenant_id: str, item: dict, variant: dict | None = None) -> pricing.Price:
    """What one piece costs now: the one price the shop, the chat and bills all use."""
    return offers(db, tenant_id, [item["id"]]).price(item, variant)


def was(p: pricing.Price) -> dict:
    """The struck-out price and the sale's end for a card, page or cart line (None when not on offer)."""
    return {"was_paise": p.base_paise if p.pct else None, "sale_ends_at": (p.sale or {}).get("ends_at")}


def _cod_holds(db, tenant_id: str, item_id: str | None = None) -> dict[tuple, int]:
    """Units promised to confirmed, unpaid COD orders per (item, variant), summed by the database
    (shop_cod_holds, migration 390): one call and a small answer however many orders the business has."""
    params = {"p_tenant_id": tenant_id, "p_item_id": item_id}
    rows = db.rpc("shop_cod_holds", params).execute().data or []
    return {(r["catalog_item_id"], r.get("variant_id") or None): int(r.get("qty") or 0) for r in rows}


def _holds(db, tenant_id: str) -> dict[tuple, int]:
    """Confirmed-COD units per (item, variant) for the whole list."""
    return _cod_holds(db, tenant_id)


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
    live = offers(db, tenant_id, [i["id"] for i in items])
    rows = []
    for i in items:
        vs = variants.get(i["id"], [])
        left, sold_out = _stock_view(i, vs, holds)
        cheapest = min((live.price(i, v) for v in vs or [None]), key=lambda p: p.now_paise)
        rows.append({"id": i["id"], "name": i["name"], "price_paise": cheapest.now_paise, **was(cheapest),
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
    """Units promised to confirmed cash-on-delivery orders that are not yet paid (all variants when
    variant_id is None)."""
    holds = _cod_holds(db, tenant_id, item_id)
    if variant_id:
        return holds.get((item_id, variant_id), 0)
    return sum(holds.values())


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
    live = offers(db, tenant_id, [item_id])
    options = []
    for v in vs:
        avail = available(db, tenant_id, item_id, v["id"])
        p = live.price(item, v)
        options.append({"variant_id": v["id"], "size": v.get("size"), "colour": v.get("colour"),
                        "price_paise": p.now_paise, "was_paise": was(p)["was_paise"],
                        "available": avail, "left": _low_left(avail, low)})
    whole = None if vs else available(db, tenant_id, item_id, None)
    own = live.price(item)
    return {
        "id": item["id"], "name": item["name"], "description": item.get("description"),
        "photos": photos_of(db, tenant_id, [item_id]).get(item_id, []),
        "price_paise": own.now_paise, **was(own), "gst_rate": float(item.get("gst_rate") or 0),
        # "left" uses the same rule as the shop list card, so the card and the page agree.
        "options": options, "available": whole, "left": None if vs else _low_left(whole, low),
    }
