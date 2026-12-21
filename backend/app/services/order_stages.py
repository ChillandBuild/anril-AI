"""Orders > named work stages: 1 to 6 steps between the order and Ready (Cutting, Stitching, Trial).

The list lives in the order settings (orders.order_settings()["stages"]). Each order keeps its own copy of the
stage it is at (deals.work_stage, work_stage_pos), so editing the list never renames an old order.
deals.work_started_at is set once an order leaves its first stage and stays set, even if it is moved back: that
order is work in progress and is never auto-cancelled (orders.close_overdue_orders).
A stage with "Tell the customer" on messages them once per order: order_stage_notices is claimed before sending.
"""
import logging
import re
import unicodedata

from app.services import orders
from app.services.orders import OrderError

logger = logging.getLogger(__name__)

MAX_STAGES, NAME_MAX, WORDS_MAX = 6, 30, 200
DEFAULT_WORDS = "Your order {order} is now at: {stage}. We'll update you at the next step."
_BLANK = re.compile(r"\{[^{}]*\}")
STAGE_MOVED = "order.stage_moved"  # activity log action


# ── the list in Order settings ───────────────────────────────────────────────

def _plain(text) -> str:
    """One line of plain text: no line breaks (a template value can't hold one) or control characters."""
    return "".join(c for c in " ".join(str(text or "").split()) if unicodedata.category(c) != "Cc")


def key_of(name) -> str:
    return _plain(name).casefold()


def one(name: str) -> dict:
    return {"name": name, "tell_customer": False, "message": ""}


def clean(raw) -> list[dict]:
    """The list as it is saved. Raises OrderError in words the owner can act on."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_STAGES:
        raise OrderError(f"Keep 1 to {MAX_STAGES} stages")
    out, seen = [], set()
    for row in raw:
        row = row if isinstance(row, dict) else {}
        name, message = _plain(row.get("name")), _plain(row.get("message"))
        if not name:
            raise OrderError("Give every stage a name")
        if len(name) > NAME_MAX:
            raise OrderError(f"A stage name can have up to {NAME_MAX} letters")
        if key_of(name) in seen:
            raise OrderError(f'The stage "{name}" is in the list twice')
        if len(message) > WORDS_MAX:
            raise OrderError(f"The message for {name} can have up to {WORDS_MAX} letters")
        if any(b.lower() not in ("{order}", "{stage}") for b in _BLANK.findall(message)):
            raise OrderError(f"In the message for {name}, only {{order}} and {{stage}} are filled in")
        seen.add(key_of(name))
        out.append({"name": name, "tell_customer": bool(row.get("tell_customer")), "message": message})
    return out


def from_saved(raw, label: str) -> list[dict]:
    """The saved list; a business that never made one has a single stage with its working label."""
    try:
        return clean(raw)
    except OrderError:
        return [one(label)]


def words(stage: dict, order: str) -> str:
    """What the customer reads: the owner's own words or the usual line, both blanks filled in one pass."""
    fill = {"{order}": order, "{stage}": stage["name"]}
    return _BLANK.sub(lambda m: fill.get(m.group(0).lower(), m.group(0)), stage.get("message") or DEFAULT_WORDS)


# ── where an order is ────────────────────────────────────────────────────────

def _place(stages: list[dict], name: str | None) -> int | None:
    return next((i for i, s in enumerate(stages) if key_of(s["name"]) == key_of(name)), None)


def current(deal: dict, stages: list[dict]) -> dict | None:
    """{"name", "position" from 0, "total", "next": name of the next stage or None}; None before work starts.
    An order whose stage was taken out of the list keeps its name; its next is what stands in that place now."""
    status, name = orders.delivery_state(deal), deal.get("work_stage")
    if status in ("none", "taken") or (not name and status != "working"):
        return None
    name = name or stages[0]["name"]
    place = _place(stages, name)
    position = place if place is not None else int(deal.get("work_stage_pos") or 0)
    after = position + 1 if place is not None else position if len(stages) > 1 else len(stages)
    going = status == "working" and deal.get("stage") not in ("lost", "quoted")
    return {"name": name, "position": position, "total": len(stages),
            "next": stages[after]["name"] if going and after < len(stages) else None}


def for_customer(deal: dict, stages: list[dict]) -> str | None:
    """The stage in words worth telling someone, while the order is being worked on. None for a business that
    never named its step ("Working on it" says nothing)."""
    now = current(deal, stages)
    if not now or deal.get("delivery_status") != "working" or deal.get("stage") in ("lost", "quoted"):
        return None
    return None if len(stages) == 1 and now["name"] == orders.DEFAULT_SETTINGS["working_label"] else now["name"]


def first(tenant_id: str) -> dict:
    """The columns of an order that starts work now."""
    return {"work_stage": orders.order_settings(tenant_id)["stages"][0]["name"], "work_stage_pos": 0}


def keep_old_name(db, tenant_id: str, old_first: str) -> None:
    """The first stage is about to get another name: orders in hand that never moved keep the one they had."""
    (db.table("deals").update({"work_stage": old_first, "work_stage_pos": 0}).eq("tenant_id", tenant_id)
     .in_("delivery_status", ["working", "ready"]).is_("work_stage", "null").execute())


# ── moving it ────────────────────────────────────────────────────────────────

NOT_NOW = {"ready": "This order is already marked ready", "shipped": "This order was already sent",
           "delivered": "This order is already delivered"}


def plan(tenant_id: str, deal: dict, wanted: str | None) -> dict | None:
    """What "working" (with or without a stage) changes on the order: {"patch", "stage", "was"}, or None when it
    is already at that stage (a double tap). `stage` is None when no stage was asked for: nobody is told."""
    stages = orders.order_settings(tenant_id)["stages"]
    if wanted is None:
        start = {} if deal.get("work_stage") else {"work_stage": stages[0]["name"], "work_stage_pos": 0}
        return {"patch": start, "stage": None, "was": None}
    status = orders.delivery_state(deal)
    if deal.get("stage") == "quoted":
        raise OrderError("The quote isn't accepted yet")
    if status in NOT_NOW:
        raise OrderError(NOT_NOW[status])
    place = _place(stages, wanted)
    if place is None:
        raise OrderError(f'"{_plain(wanted)[:NAME_MAX]}" is not in Order settings any more. Refresh and pick again.')
    now, stage = current(deal, stages), stages[place]
    if now and key_of(now["name"]) == key_of(stage["name"]):
        return None
    patch = {"work_stage": stage["name"], "work_stage_pos": place}
    if (now or place > 0) and not deal.get("work_started_at"):
        patch["work_started_at"] = orders._now().isoformat()
    return {"patch": patch, "stage": stage, "was": now["name"] if now else None}


def claim(db, tenant_id: str, deal_id: str, name: str) -> bool:
    """True the first time this order's customer is told about this stage."""
    try:
        db.table("order_stage_notices").insert({"tenant_id": tenant_id, "deal_id": deal_id, "stage_key": key_of(name)}).execute()
        return True
    except Exception as e:
        if not orders._is_duplicate_ref(e):
            logger.warning(f"Order {deal_id}: stage message not claimed, so not sent: {e}")
        return False


async def tell(db, tenant_id: str, deal_id: str, stage: dict, *, user_id: str | None, sender: dict | None) -> dict | None:
    """The stage message, once per stage per order. One that never left (no number, 24 hours over and no template)
    gives its claim back, so it can still go later; "send_failed" may have gone, so it is not tried again."""
    if not stage["tell_customer"] or not claim(db, tenant_id, deal_id, stage["name"]):
        return None
    out = await orders.notify(db, tenant_id, deal_id, "stage", user_id=user_id, sender=sender, extra={"_stage": stage})
    if not out["sent"] and out["reason"] != "send_failed":
        try:
            (db.table("order_stage_notices").delete().eq("tenant_id", tenant_id).eq("deal_id", deal_id)
             .eq("stage_key", key_of(stage["name"])).execute())
        except Exception as e:
            logger.warning(f"Order {deal_id}: stage claim not given back: {e}")
    return out


def moves(db, tenant_id: str, deal_id: str) -> list[dict]:
    """"Cutting → Stitching by Ravi", oldest first (the last 50)."""
    try:
        rows = (db.table("app_audit_logs").select("metadata, created_at").eq("tenant_id", tenant_id)
                .eq("action", STAGE_MOVED).eq("target_id", deal_id).order("created_at", desc=True)
                .limit(50).execute().data or [])
    except Exception:
        return []
    return [{"from": (r.get("metadata") or {}).get("from"), "to": (r.get("metadata") or {}).get("to"),
             "by": (r.get("metadata") or {}).get("by_name"), "at": r.get("created_at")} for r in reversed(rows)]
