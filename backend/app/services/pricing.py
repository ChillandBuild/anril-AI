"""One price for an item everywhere: the shop, the chat and bills (docs/plans/offers.md D1).

Before this the shop showed the plain catalogue price while a bill took a batch's % off, so the two could
disagree. Now every path asks here. A live sale takes its % off; a batch on its own % off (Batches & expiry)
does too, but the two never stack: the bigger % applies and the clash is flagged for the owner to fix.
"""
from datetime import datetime, timezone
from typing import NamedTuple


class Price(NamedTuple):
    base_paise: int       # the catalogue (or size/colour) price
    now_paise: int        # what the customer pays per piece
    pct: int              # the % taken off (0 = none)
    sale: dict | None     # the sale whose % applies (None when there's none, or a batch % is bigger)
    clash: bool           # a sale and a batch % both apply: the owner should fix one


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def ts(value) -> datetime | None:
    """An ISO time as an aware datetime (None when it isn't one)."""
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def day_words(value) -> str:
    """'Sun 2 Nov' in India time (a sale's or a code's end)."""
    from app.services.booking_messages import IST
    dt = ts(value)
    if not dt:
        return ""
    local = dt.astimezone(IST)
    return f"{local:%a} {local.day} {local:%b}"


def rupees(paise: int) -> str:
    """₹1,000 (whole rupees when exact), as deals._rupees."""
    if paise % 100 == 0:
        return f"₹{paise // 100:,}"
    return f"₹{paise / 100:,.2f}"


def live_sales(db, tenant_id: str, now: datetime | None = None) -> dict[str, dict]:
    """{item id: sale} for this business's switched-on sales running now (an item is in one sale at a time;
    sales.save_sale refuses overlaps, so if two ever did, the one ending first wins)."""
    now = now or utcnow()
    rows = (db.table("sales").select("id, name, pct, item_ids, starts_at, ends_at").eq("tenant_id", tenant_id)
            .eq("enabled", True).lte("starts_at", _iso(now)).gt("ends_at", _iso(now)).execute().data or [])
    out: dict[str, dict] = {}
    for s in sorted(rows, key=lambda r: str(r.get("ends_at"))):
        for item_id in s.get("item_ids") or []:
            out.setdefault(str(item_id), s)
    return out


def base_price(item: dict, variant: dict | None = None) -> int:
    if variant and variant.get("price_paise") is not None:
        return int(variant["price_paise"])
    return int(item.get("price_paise") or 0)


def price_of(base_paise: int, *, sale: dict | None = None, batch_pct: int = 0) -> Price:
    sale_pct = int((sale or {}).get("pct") or 0)
    batch_pct = int(batch_pct or 0)
    pct = max(sale_pct, batch_pct)
    now = round(base_paise * (100 - pct) / 100) if pct else base_paise
    return Price(base_paise, now, pct, sale if sale_pct and sale_pct >= batch_pct else None,
                 bool(sale_pct and batch_pct))


def price_of_row(row: dict, item_id) -> Price:
    """The price of an AI catalogue row (ai_reply._attach_variants puts the live sales and batch % offs on it)."""
    return price_of(int(row["price_paise"]), sale=(row.get("sales") or {}).get(item_id),
                    batch_pct=(row.get("offers") or {}).get(item_id) or 0)


class Offers:
    """The live sales and batch % offs for a set of items, read once per request."""

    def __init__(self, sales: dict[str, dict], batch_pcts: dict[tuple, int]):
        self.sales = sales
        self.batch_pcts = batch_pcts

    def sale_of(self, item_id) -> dict | None:
        return self.sales.get(str(item_id))

    def price(self, item: dict, variant: dict | None = None) -> Price:
        batch = 0
        if item.get("tracks_batches") is True:          # bills only take batch % for these (deals._resolve_lines)
            batch = self.batch_pcts.get((str(item["id"]), str(variant["id"]) if variant else None), 0)
        return price_of(base_price(item, variant), sale=self.sale_of(item.get("id")), batch_pct=batch)


NO_OFFERS = Offers({}, {})


def offers_for(db, tenant_id: str, item_ids, now: datetime | None = None) -> Offers:
    from app.services.stock_batches import batch_pcts
    ids = [str(i) for i in dict.fromkeys(item_ids or [])]
    return Offers(live_sales(db, tenant_id, now), batch_pcts(db, tenant_id, ids) if ids else {})
