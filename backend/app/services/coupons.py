"""Coupon codes (docs/plans/offers.md D3): % or ₹ off with an end date, and optionally a minimum order,
a cap on total uses, once per customer and only some items. Applied on top of sale prices.

A use is counted when the order is placed (redeem, one locked database step: redeem_coupon, migration 411)
and freed when the order is cancelled (release, from deals.mark_lost). Messages from check and redeem are
shown to the customer as they are.
"""
import logging
import re
from datetime import datetime
from typing import NamedTuple

from app.services.pricing import day_words, rupees, ts, utcnow  # noqa: F401  (utcnow: tests patch it here)

logger = logging.getLogger(__name__)

CODE_RE = re.compile(r"^[A-Z0-9]{3,20}$")
NOT_FOUND = "We couldn't find that code"


class CouponError(ValueError):
    pass


class CouponCheck(NamedTuple):
    ok: bool
    discount_paise: int
    message: str
    coupon: dict | None


def normalize(code) -> str:
    return "".join(str(code or "").split()).upper()


def _int(value, default=None):
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise ValueError
    return int(value)


def _clean(db, tenant_id: str, data: dict) -> dict:
    code = normalize(data.get("code"))
    if not CODE_RE.match(code):
        raise CouponError("A code is 3 to 20 letters or numbers (no spaces)")
    kind = data.get("kind")
    if kind not in ("pct", "flat"):
        raise CouponError("Pick % off or ₹ off")
    try:
        value = _int(data.get("value"), 0)
        min_order = _int(data.get("min_order_paise"), 0)
        max_uses = _int(data.get("max_uses"))
    except (TypeError, ValueError):
        raise CouponError("Use whole numbers for the amounts")
    if kind == "pct" and not 1 <= value <= 90:
        raise CouponError("Pick a % from 1 to 90")
    if kind == "flat" and value <= 0:
        raise CouponError("Pick how many rupees off")
    if min_order < 0:
        raise CouponError("The minimum order can't be below ₹0")
    if max_uses is not None and max_uses < 1:
        raise CouponError("Uses must be 1 or more, or left empty")
    ids = [str(i) for i in dict.fromkeys(data.get("item_ids") or [])] or None
    if ids:
        if len(ids) > 500:
            raise CouponError("A code can cover up to 500 items")
        found = db.table("catalog_items").select("id").eq("tenant_id", tenant_id).in_("id", ids).execute().data or []
        if len(found) != len(ids):
            raise CouponError("Pick items from your own catalogue")
    starts, ends = ts(data.get("starts_at")), ts(data.get("ends_at"))
    if not starts or not ends:
        raise CouponError("Pick a start and an end")
    if ends <= starts:
        raise CouponError("The end must be after the start")
    return {"code": code, "kind": kind, "value": value, "min_order_paise": min_order, "max_uses": max_uses,
            "once_per_customer": data.get("once_per_customer") is not False, "item_ids": ids,
            "starts_at": starts.isoformat(), "ends_at": ends.isoformat(), "enabled": data.get("enabled") is not False}


def save_coupon(db, tenant_id: str, data: dict, user_id: str | None, coupon_id: str | None = None) -> dict:
    """Create (or, with coupon_id, change) a code. Raises CouponError."""
    row = _clean(db, tenant_id, data)
    same = db.table("coupons").select("id").eq("tenant_id", tenant_id).eq("code", row["code"]).execute().data or []
    if any(str(r["id"]) != str(coupon_id) for r in same):
        raise CouponError(f"You already have the code {row['code']}")
    now = utcnow().isoformat()
    if coupon_id:
        saved = (db.table("coupons").update({**row, "updated_at": now}).eq("tenant_id", tenant_id)
                 .eq("id", coupon_id).execute().data or [])
        if not saved:
            raise CouponError("That code doesn't exist")
        return saved[0]
    return db.table("coupons").insert({**row, "tenant_id": tenant_id, "created_by": user_id,
                                       "created_at": now, "updated_at": now}).execute().data[0]


def _counts(db, table: str, coupon_ids: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    if coupon_ids:
        for r in db.table(table).select("coupon_id").in_("coupon_id", coupon_ids).limit(50000).execute().data or []:
            out[str(r["coupon_id"])] = out.get(str(r["coupon_id"]), 0) + 1
    return out


def use_count(db, coupon_id) -> int:
    """How many orders used this code (counted by the database, not by reading every use)."""
    return int(db.table("coupon_uses").select("id", count="exact").eq("coupon_id", str(coupon_id)).limit(1)
               .execute().count or 0)


def list_coupons(db, tenant_id: str) -> list[dict]:
    rows = (db.table("coupons").select("*").eq("tenant_id", tenant_id).order("created_at", desc=True)
            .limit(200).execute().data or [])
    ids = [str(r["id"]) for r in rows]
    uses, sent = _counts(db, "coupon_uses", ids), _counts(db, "coupon_sends", ids)
    now = utcnow()
    return [{**r, "uses": uses.get(str(r["id"]), 0), "sent": sent.get(str(r["id"]), 0),
             "live": bool(r.get("enabled") and ts(r["starts_at"]) <= now < ts(r["ends_at"]))} for r in rows]


def delete_coupon(db, tenant_id: str, coupon_id: str) -> bool:
    """A code nobody has used can go; a used one is switched off instead (its orders keep their record)."""
    rows = db.table("coupons").select("code").eq("tenant_id", tenant_id).eq("id", coupon_id).execute().data or []
    if not rows:
        return False
    if db.table("coupon_uses").select("id").eq("coupon_id", coupon_id).limit(1).execute().data:
        raise CouponError(f"{rows[0]['code']} has been used. Switch it off instead")
    return bool(db.table("coupons").delete().eq("tenant_id", tenant_id).eq("id", coupon_id).execute().data)


def find(db, tenant_id: str, code) -> dict | None:
    code = normalize(code)
    if not CODE_RE.match(code):
        return None
    rows = (db.table("coupons").select("*").eq("tenant_id", tenant_id).eq("code", code).eq("enabled", True)
            .limit(1).execute().data or [])
    return rows[0] if rows else None


def _no(message: str, coupon: dict | None = None) -> CouponCheck:
    return CouponCheck(False, 0, message, coupon)


def check(db, tenant_id: str, code, lead_id: str | None, lines: list[dict], now: datetime | None = None) -> CouponCheck:
    """Whether the code works for these lines and how much it takes off.
    lines = [{catalog_item_id, qty, unit_price_paise}] at the price the customer pays (sale prices included)."""
    now = now or utcnow()
    coupon = find(db, tenant_id, code)
    if not coupon:
        return _no(NOT_FOUND)
    name = coupon["code"]
    if ts(coupon["starts_at"]) > now:
        return _no(f"{name} starts on {day_words(coupon['starts_at'])}", coupon)
    if ts(coupon["ends_at"]) <= now:
        return _no(f"{name} has ended", coupon)
    if coupon.get("once_per_customer", True) and lead_id and (
            db.table("coupon_uses").select("id").eq("coupon_id", coupon["id"]).eq("once_key", lead_id)
            .limit(1).execute().data):
        return _no(f"You've already used {name}", coupon)
    if coupon.get("max_uses") is not None and use_count(db, coupon["id"]) >= coupon["max_uses"]:
        return _no(f"{name} has run out", coupon)
    only = {str(i) for i in coupon.get("item_ids") or []}
    total = sum(int(li["unit_price_paise"]) * int(li["qty"]) for li in lines)
    eligible = sum(int(li["unit_price_paise"]) * int(li["qty"]) for li in lines
                   if not only or str(li.get("catalog_item_id")) in only)
    if eligible <= 0:
        return _no(f"{name} doesn't apply to these items", coupon)
    if total < int(coupon.get("min_order_paise") or 0):
        return _no(f"Add {rupees(int(coupon['min_order_paise']) - total)} more to use {name}", coupon)
    off = round(eligible * int(coupon["value"]) / 100) if coupon["kind"] == "pct" else min(int(coupon["value"]), eligible)
    return CouponCheck(True, off, f"{name} applied: {rupees(off)} off", coupon)


_REDEEM = {"used": "You've already used {code}", "run_out": "{code} has run out", "missing": NOT_FOUND}


def redeem(db, tenant_id: str, coupon_id: str, lead_id: str | None, deal_id: str, discount_paise: int) -> str | None:
    """Count one use for this order. None when it's counted, else the customer-facing reason it wasn't."""
    status = db.rpc("redeem_coupon", {"p_tenant_id": tenant_id, "p_coupon_id": coupon_id, "p_lead_id": lead_id,
                                      "p_deal_id": deal_id, "p_discount_paise": int(discount_paise)}).execute().data
    if status == "ok":
        return None
    rows = db.table("coupons").select("code").eq("id", coupon_id).limit(1).execute().data or []
    return _REDEEM.get(status, NOT_FOUND).format(code=rows[0]["code"] if rows else "That code")


def release(db, tenant_id: str, deal_id: str) -> None:
    """A cancelled order gives its code back."""
    db.table("coupon_uses").delete().eq("tenant_id", tenant_id).eq("deal_id", deal_id).execute()


# ---------------------------------------------------------------- broadcasts (docs/plans/offers.md D6)

COUPON_CODE, OFFER_LINK = "@coupon_code", "@offer_link"   # reserved blank names in a broadcast's mapping


def check_mapping(mapping, coupon_id) -> None:
    """A "Coupon code" or "Offer link" blank needs a coupon picked for the broadcast, and a picked coupon needs one
    of those blanks: otherwise everyone is recorded as "got the code" (and reminded of it) without seeing it."""
    used = any(m in (COUPON_CODE, OFFER_LINK) for m in mapping or [])
    if not coupon_id and used:
        raise CouponError("Pick a coupon for the Coupon code and Offer link blanks")
    if coupon_id and not used:
        raise CouponError("Put the code in the message: use Coupon code or Offer link for a blank, or pick No coupon")


def for_broadcast(db, tenant_id: str, coupon_id: str) -> dict:
    """The code a broadcast sends: this business's, switched on and not ended. Raises CouponError."""
    rows = (db.table("coupons").select("*").eq("tenant_id", tenant_id).eq("id", str(coupon_id))
            .eq("enabled", True).limit(1).execute().data or [])
    if not rows:
        raise CouponError("Pick one of your codes")
    if ts(rows[0]["ends_at"]) <= utcnow():
        raise CouponError(f"{rows[0]['code']} has ended. Pick a code that's still on")
    return rows[0]


def broadcast_values(db, tenant_id: str, coupon: dict, lead_id: str | None, mapping) -> dict:
    """The blanks for one person: the code, and (only when the template asks for it) their own shop link
    that opens with the code applied."""
    out = {COUPON_CODE: coupon["code"]}
    if OFFER_LINK in (mapping or []):
        if not lead_id:  # a shop link is per customer; the send loop records this person as failed
            raise CouponError("This number has no customer record, so it has no offer link")
        from app.services import shop_links
        out[OFFER_LINK] = shop_links.shop_url(shop_links.issue_token(db, tenant_id, lead_id), code=coupon["code"])
    return out


def fill_values(db, tenant_id: str, coupon: dict | None, lead_id: str | None, mapping, values: dict | None) -> dict:
    """One person's blank values: their list columns, plus the code and offer link when a coupon goes out."""
    values = values or {}
    return {**values, **broadcast_values(db, tenant_id, coupon, lead_id, mapping)} if coupon else values


def record_send(db, tenant_id: str, coupon_id: str, lead_id: str | None, broadcast_id: str | None) -> None:
    """This person got the code (for "Got the code, didn't use it"). Once per broadcast; never raises."""
    if not lead_id:
        return
    try:
        db.table("coupon_sends").upsert(
            {"tenant_id": tenant_id, "coupon_id": coupon_id, "lead_id": lead_id, "broadcast_id": broadcast_id},
            on_conflict="coupon_id,lead_id,broadcast_id", ignore_duplicates=True).execute()
    except Exception as e:
        logger.warning("Coupon send not recorded (coupon %s, lead %s): %s", coupon_id, lead_id, e)
