"""Sales: one % off on picked items, from a start to an end (docs/plans/offers.md D2).

An item is in one sale at a time: an overlapping sale with the same item is refused. An item whose batch has
its own % off (Batches & expiry) is saved but flagged: the two never stack (services/pricing.py), and the
owner fixes one of them.
"""

from app.services.pricing import day_words, ts as _ts, utcnow  # noqa: F401  (tests patch utcnow here)


class SaleError(ValueError):
    pass


def _clean(db, tenant_id: str, data: dict) -> dict:
    name = str(data.get("name") or "").strip()
    if not name or len(name) > 60:
        raise SaleError("Give the sale a name (up to 60 letters)")
    pct = data.get("pct")
    if not isinstance(pct, int) or isinstance(pct, bool) or not 1 <= pct <= 90:
        raise SaleError("Pick a % from 1 to 90")
    ids = [str(i) for i in dict.fromkeys(data.get("item_ids") or [])]
    if not ids:
        raise SaleError("Pick at least one item")
    if len(ids) > 500:
        raise SaleError("A sale can have up to 500 items")
    found = (db.table("catalog_items").select("id").eq("tenant_id", tenant_id).in_("id", ids).execute().data or [])
    if len(found) != len(ids):
        raise SaleError("Pick items from your own catalogue")
    starts, ends = _ts(data.get("starts_at")), _ts(data.get("ends_at"))
    if not starts or not ends:
        raise SaleError("Pick a start and an end")
    if ends <= starts:
        raise SaleError("The end must be after the start")
    return {"name": name, "pct": pct, "item_ids": ids, "starts_at": starts.isoformat(), "ends_at": ends.isoformat(),
            "enabled": data.get("enabled") is not False}


def _names(db, tenant_id: str, ids) -> dict[str, str]:
    ids = list(ids)
    if not ids:
        return {}
    return {str(r["id"]): r.get("name") or "" for r in (db.table("catalog_items").select("id, name")
            .eq("tenant_id", tenant_id).in_("id", ids).execute().data or [])}


def _overlap(db, tenant_id: str, row: dict, sale_id: str | None) -> None:
    others = (db.table("sales").select("id, name, item_ids, ends_at").eq("tenant_id", tenant_id).eq("enabled", True)
              .lt("starts_at", row["ends_at"]).gt("ends_at", row["starts_at"]).execute().data or [])
    mine = set(row["item_ids"])
    for other in others:
        if sale_id and str(other["id"]) == str(sale_id):
            continue
        shared = [i for i in other.get("item_ids") or [] if str(i) in mine]
        if shared:
            name = _names(db, tenant_id, [shared[0]]).get(str(shared[0]), "An item")
            raise SaleError(f"{name} is already in {other['name']} till {day_words(other['ends_at'])}")


def clashes(db, tenant_id: str, item_ids) -> list[dict]:
    """Items that also have a batch on its own % off: [{item_id, name, batch_pct}] (the bigger % applies)."""
    from app.services.stock_batches import batch_pcts
    ids = [str(i) for i in item_ids or []]
    by_item: dict[str, int] = {}
    for (item, _variant), pct in batch_pcts(db, tenant_id, ids).items():
        by_item[item] = max(pct, by_item.get(item, 0))
    names = _names(db, tenant_id, by_item)
    return [{"item_id": i, "name": names.get(i, ""), "batch_pct": by_item[i]} for i in ids if i in by_item]


def save_sale(db, tenant_id: str, data: dict, user_id: str | None, sale_id: str | None = None) -> dict:
    """Create (or, with sale_id, change) a sale. Returns {"sale", "clashes"}. Raises SaleError."""
    row = _clean(db, tenant_id, data)
    if row["enabled"]:
        _overlap(db, tenant_id, row, sale_id)
    now = utcnow().isoformat()
    if sale_id:
        saved = (db.table("sales").update({**row, "updated_at": now}).eq("tenant_id", tenant_id).eq("id", sale_id)
                 .execute().data or [])
        if not saved:
            raise SaleError("That sale doesn't exist")
    else:
        saved = db.table("sales").insert({**row, "tenant_id": tenant_id, "created_by": user_id,
                                          "created_at": now, "updated_at": now}).execute().data or []
    return {"sale": saved[0], "clashes": clashes(db, tenant_id, row["item_ids"])}


def list_sales(db, tenant_id: str) -> list[dict]:
    rows = (db.table("sales").select("*").eq("tenant_id", tenant_id).order("starts_at", desc=True)
            .limit(200).execute().data or [])
    now = utcnow()
    out = []
    for r in rows:
        starts, ends = _ts(r.get("starts_at")), _ts(r.get("ends_at"))
        out.append({**r, "live": bool(r.get("enabled") and starts and ends and starts <= now < ends),
                    "clashes": clashes(db, tenant_id, r.get("item_ids"))})
    return out


def delete_sale(db, tenant_id: str, sale_id: str) -> bool:
    return bool(db.table("sales").delete().eq("tenant_id", tenant_id).eq("id", sale_id).execute().data)
