"""The fixed list of what can be done from WhatsApp. Not on the list = not possible: broadcasts, refunds,
deletes, the team, payment settings and the plan stay in Anril."""
import time

from app.owner_wa.actions import bookings, chats, listings, shop
from app.owner_wa.actions.base import Action, Owner

ACTIONS: dict[str, Action] = {a.name: a for a in [*chats.ACTIONS, *shop.ACTIONS, *bookings.ACTIONS, *listings.ACTIONS]}
UNDOS = {**chats.UNDOS, **bookings.UNDOS}       # steps only an Undo can run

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
    parts = frozenset(k for k, on in found.items() if on)
    _parts[o.tenant_id] = (time.monotonic(), parts)
    return parts


def offered(o: Owner) -> list[Action]:
    parts = parts_in_use(o)
    return [a for a in ACTIONS.values() if a.part in parts]


def runner(name: str):
    """The function that makes this change, or None."""
    if name in UNDOS:
        return UNDOS[name]
    action = ACTIONS.get(name)
    return action.run if action and action.prepare else None
