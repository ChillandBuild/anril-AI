"""The fixed list of what can be done from WhatsApp. Not on the list = not possible: broadcasts, refunds,
deletes, the team, payment settings and the plan stay in Anril."""
import time
from dataclasses import replace

from app.owner_wa.actions import bookings, chats, listings, shop
from app.owner_wa.actions.base import Action, Owner

OWNER_ONLY = "owner"    # no role holds this key, so only the owner passes (as require_owner in the dashboard)
# What each one takes, the same permission its page or route takes in the dashboard. One table, so it can be checked
# in one place. A name missing here fails at import.
NEEDS = {
    "who_is_waiting": "conversations.view", "reply_to_customer": "conversations.reply", "mark_done": "conversations.reply",
    "ai_for_customer": "conversations.reply", "add_note": "conversations.view", "teach_answer": OWNER_ONLY,
    "mark_sold_out": "catalog.manage", "back_in_stock": "catalog.manage", "set_stock": "catalog.manage",
    "add_stock": "catalog.manage", "set_price": "catalog.manage", "property_units": "catalog.manage",
    "property_price": "catalog.manage", "course_batch": "catalog.manage",
    "open_orders": "deals.view", "order_ready": "deals.manage", "order_shipped": "deals.manage",
    "order_delivered": "deals.manage", "order_stage": "deals.manage", "payment_received": "deals.manage", "send_pay_link": "deals.manage",
    "payment_reminder": "deals.manage",
    "day_bookings": "bookings.view", "move_booking": "bookings.manage", "cancel_booking": "bookings.manage",
    "close_day": "bookings.manage",
    # undo steps
    "reopen": "conversations.reply", "remove_note": "conversations.view", "forget_answer": OWNER_ONLY,
    "reopen_day": "bookings.manage",
    # buttons that are not actions
    "accept_request": "deals.manage", "decline_request": "deals.manage",
}
ACTIONS: dict[str, Action] = {a.name: replace(a, needs=NEEDS[a.name])
                              for a in [*chats.ACTIONS, *shop.ACTIONS, *bookings.ACTIONS, *listings.ACTIONS]}
UNDOS = {**chats.UNDOS, **bookings.UNDOS}       # steps only an Undo can run
assert set(UNDOS) <= set(NEEDS)

_PART_SECONDS = 600
_parts: dict[str, tuple[float, frozenset[str]]] = {}


def parts_in_use(o: Owner) -> frozenset[str]:
    """Which parts this business uses, so an astrologer is never offered "sold out". Remembered 10 minutes."""
    hit = _parts.get(o.tenant_id)
    if hit and time.monotonic() - hit[0] < _PART_SECONDS:
        return hit[1]

    def has(table: str, *types: str) -> bool:
        q = o.db.table(table).select("id").eq("tenant_id", o.tenant_id)
        return bool((q.in_("item_type", list(types)) if types else q).limit(1).execute().data)
    sells = (o.db.table("catalog_items").select("id").eq("tenant_id", o.tenant_id).neq("item_type", "property")
             .neq("item_type", "course").limit(1).execute().data)
    found = {"chats": True, "stock": bool(sells), "orders": has("deals"), "bookings": has("booking_services"),
             "property": has("catalog_items", "property"), "courses": has("catalog_items", "course")}
    if found["orders"]:                         # moving between named stages, only when the business has more than one
        found["stages"] = len(shop._stages(o)) > 1
    parts = frozenset(k for k, on in found.items() if on)
    _parts[o.tenant_id] = (time.monotonic(), parts)
    return parts


def offered(o: Owner) -> list[Action]:
    """What this business uses and this person's role allows: the AI and the menus never see the rest."""
    parts = parts_in_use(o)
    return [a for a in ACTIONS.values() if a.part in parts and o.can(a.needs)]


def check(o: Owner, name: str) -> None:
    """Raises Refused when this person's role does not allow it. Asked again at every step, a Yes included."""
    o.check(NEEDS.get(name, OWNER_ONLY))


def runner(name: str):
    """The function that makes this change, or None."""
    if name in UNDOS:
        return UNDOS[name]
    action = ACTIONS.get(name)
    return action.run if action and action.prepare else None
