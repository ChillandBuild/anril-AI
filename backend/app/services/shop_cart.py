"""The customer's shop cart (one per tenant + customer) and their saved delivery addresses."""
from datetime import datetime, timezone

from app.services import shop_catalog
from app.services.shop_pricing import quote
from app.services.shop_settings import ShopError

MAX_QTY = 10


def get_lines(db, tenant_id: str, lead_id: str) -> list[dict]:
    rows = (db.table("shop_carts").select("lines").eq("tenant_id", tenant_id).eq("lead_id", lead_id)
            .limit(1).execute().data or [])
    lines = rows[0].get("lines") if rows else None
    return list(lines) if isinstance(lines, list) else []


def _save(db, tenant_id: str, lead_id: str, lines: list[dict]) -> None:
    db.table("shop_carts").upsert(
        {"tenant_id": tenant_id, "lead_id": lead_id, "lines": lines,
         "updated_at": datetime.now(timezone.utc).isoformat()},
        on_conflict="tenant_id,lead_id").execute()


def clear(db, tenant_id: str, lead_id: str) -> None:
    """Empty the cart once its order is placed."""
    _save(db, tenant_id, lead_id, [])


def restore_from_order(db, tenant_id: str, lead_id: str, deal_id: str) -> None:
    """An abandoned online order was cancelled: its goods go back into the cart (only when the cart is empty,
    so nothing the customer added since is touched). Never raises."""
    try:
        if get_lines(db, tenant_id, lead_id):
            return
        items = (db.table("deal_items").select("catalog_item_id, variant_id, qty").eq("deal_id", deal_id)
                 .eq("tenant_id", tenant_id).execute().data or [])
        lines = [{"item_id": i["catalog_item_id"], "variant_id": i.get("variant_id") or None, "qty": int(i["qty"])}
                 for i in items if i.get("catalog_item_id")]
        if lines:
            _save(db, tenant_id, lead_id, lines)
    except Exception:
        pass


def set_line(db, tenant_id: str, lead_id: str, item_id: str, variant_id: str | None, qty: int) -> list[dict]:
    lines = [ln for ln in get_lines(db, tenant_id, lead_id)
             if not (ln["item_id"] == item_id and (ln.get("variant_id") or None) == (variant_id or None))]
    qty = int(qty)
    if qty > 0:
        if not shop_catalog.ready_item(db, tenant_id, item_id):
            raise ShopError("This product is not available right now.")
        has_variants = bool(shop_catalog.variants_of(db, tenant_id, [item_id]).get(item_id))
        if has_variants and not variant_id:
            raise ShopError("Please pick a size or colour.")
        if variant_id and not any(v["id"] == variant_id for v in shop_catalog.variants_of(
                db, tenant_id, [item_id]).get(item_id, [])):
            raise ShopError("That size or colour is not available.")
        left = shop_catalog.available(db, tenant_id, item_id, variant_id)
        cap = MAX_QTY if left is None else min(MAX_QTY, left)
        if cap <= 0:
            raise ShopError("Sorry, this is sold out.")
        lines.append({"item_id": item_id, "variant_id": variant_id or None, "qty": min(qty, cap)})
    _save(db, tenant_id, lead_id, lines)
    return lines


def view(db, tenant_id: str, lead_id: str, settings: dict, payment: str = "online") -> dict:
    out, goods, kept = [], [], []
    stored = get_lines(db, tenant_id, lead_id)
    live = shop_catalog.offers(db, tenant_id, [ln["item_id"] for ln in stored])
    for ln in stored:
        item = shop_catalog.ready_item(db, tenant_id, ln["item_id"])
        if not item:
            continue  # product was unpublished since it was added: dropped below, or checkout stays blocked
        variant = None
        if ln.get("variant_id"):
            variant = next((v for v in shop_catalog.variants_of(db, tenant_id, [item["id"]]).get(item["id"], [])
                            if v["id"] == ln["variant_id"]), None)
            if not variant:
                continue
        kept.append(ln)
        offer = live.price(item, variant)
        price = offer.now_paise
        left = shop_catalog.available(db, tenant_id, item["id"], ln.get("variant_id"))
        qty = int(ln["qty"])
        label = " / ".join(p for p in ((variant or {}).get("size"), (variant or {}).get("colour")) if p)
        photo = (shop_catalog.photos_of(db, tenant_id, [item["id"]], per_item=1).get(item["id"]) or [None])[0]
        out.append({"item_id": item["id"], "variant_id": ln.get("variant_id"), "name": item["name"],
                    "photo_url": photo, "label": label, "unit_price_paise": price, **shop_catalog.was(offer), "qty": qty,
                    "short": left is not None and qty > left})
        goods.append({"unit_price_paise": price, "qty": qty, "gst_rate": item.get("gst_rate") or 0})
    if len(kept) != len(stored):
        _save(db, tenant_id, lead_id, kept)
    return {"lines": out, **quote(goods, settings, payment)}


def saved_addresses(db, tenant_id: str, lead_id: str) -> list[dict]:
    """Name, city and pincode only; the street never leaves the server."""
    rows = (db.table("customer_addresses").select("id, name, city, pincode, last_used_at")
            .eq("tenant_id", tenant_id).eq("lead_id", lead_id)
            .order("last_used_at", desc=True).limit(3).execute().data or [])
    return [{"id": r["id"], "name": r.get("name"), "city": r.get("city"), "pincode": r.get("pincode")} for r in rows]
