"""Who a WhatsApp sender is, when their phone number may be missing.

Since April 2026 Meta sends every WhatsApp user's WhatsApp ID (a business-scoped user ID, BSUID, such as
"IN.13491208655302741918") on every message and status webhook. A user who turns on a username arrives
WITHOUT a phone number unless that business number chatted with them in the last 30 days, so a brand-new
person with a username has only the ID. Rules (Prem, 2026-12-07/10):
  - Match a lead by WhatsApp ID first, then by phone. Every match saves what is new (ID, @username, phone),
    so a lead seen today is still found tomorrow when Meta leaves its phone out.
  - A phoneless lead whose phone turns up, while an older lead already has that phone, is JOINED into the
    older one (join_wa_lead, migration 391): the chat moves, the phoneless lead is hidden, and anything
    else it holds (orders, calls...) stays and is named in a pinned note on the older lead.
  - Only WhatsApp's own "Share my number" reply sets a phone (shared_phone); a forwarded contact card never.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# Two-letter country code, a dot, an optional "ENT." (parent IDs), up to 128 letters and digits.
_BSUID = re.compile(r"^[A-Z]{2}\.(?:ENT\.)?[A-Za-z0-9]{1,128}$")
_IDENTITY = "id,phone,wa_user_id,wa_username,deleted_at"
_USERNAME_MAX = 64

# Table names join_wa_lead reports, in the words the team uses.
_TABLE_WORDS = {
    "deals": "orders", "bookings": "bookings", "call_logs": "calls", "voice_campaign_calls": "calls",
    "intake_sessions": "a booking in progress", "shop_carts": "a cart", "customer_addresses": "an address",
    "customer_feedback": "feedback", "sms_messages": "SMS", "whatsapp_form_responses": "form answers",
    "whatsapp_form_bookings": "form bookings", "follow_up_jobs": "follow-ups",
}  # keep in step with the table list in join_wa_lead (migration 391)

# Leads whose WhatsApp ID this process already saved from a status: a broadcast brings thousands of delivered
# statuses for the same few leads, and each would otherwise cost a write. Bounded; cleared when full.
_LINKED: set[tuple[str, str]] = set()
_LINKED_MAX = 50_000

# Ends the outbound message the team's "Ask for number" writes (routes/leads.py). A "Share my number" reply
# only counts when one of these went to the lead, at any time (Prem, 2026-12-10).
ASK_NUMBER_TAG = "[Share my number]"


def is_unique_violation(e: Exception) -> bool:
    """The database refused a row because it would break a unique index (another webhook got there first)."""
    return "duplicate key" in str(e) or "23505" in str(e)


def asked_for_number(db, tenant_id: str, lead_id: str) -> bool:
    """Did the team ever press Ask for number on this lead?"""
    rows = (db.table("messages").select("id").eq("tenant_id", tenant_id).eq("lead_id", lead_id)
            .eq("direction", "outbound").like("content", f"%{ASK_NUMBER_TAG}")
            .limit(1).execute().data or [])
    return bool(rows)


@dataclass(frozen=True)
class WaSender:
    phone: str      # "+<digits>" or ""
    user_id: str    # a valid WhatsApp ID or ""
    username: str
    name: str


def is_bsuid(value) -> bool:
    return isinstance(value, str) and bool(_BSUID.match(value))


def _plus(wa_id) -> str:
    wa_id = str(wa_id or "").strip()
    return f"+{wa_id}" if wa_id and not wa_id.startswith("+") else wa_id


def sender_from(value: dict, msg: dict) -> WaSender:
    """The sender of one inbound message, from the message and its matching `contacts` entry."""
    wa_from = str(msg.get("from") or "").strip()
    user_id = str(msg.get("from_user_id") or "").strip()
    contacts = [c for c in (value.get("contacts") or []) if isinstance(c, dict)]
    contact = next((c for c in contacts if user_id and c.get("user_id") == user_id), None) \
        or next((c for c in contacts if wa_from and c.get("wa_id") == wa_from), None) \
        or (contacts[0] if len(contacts) == 1 else {})
    if not user_id:
        user_id = str(contact.get("user_id") or "").strip()
    profile = contact.get("profile") or {}
    return WaSender(
        phone=_plus(wa_from),
        user_id=user_id if is_bsuid(user_id) else "",
        username=str(profile.get("username") or "").strip()[:_USERNAME_MAX],
        name=str(profile.get("name") or "").strip(),
    )


def address(row: dict) -> str:
    """Where a WhatsApp message to this lead goes: the phone, else the WhatsApp ID."""
    return (row or {}).get("phone") or (row or {}).get("wa_user_id") or ""


LABEL_COLUMNS = "name,wa_username,phone"


def lead_label(row: dict | None, fallback: str = "A customer") -> str:
    """How alerts name a customer, in the app's order (lib/leadLabel): the name, else @username, else the
    phone. `fallback` only when none is saved; select LABEL_COLUMNS for it."""
    row = row or {}
    name = (row.get("name") or "").strip()
    if name:
        return name
    if row.get("wa_username"):
        return f"@{row['wa_username']}"
    return row.get("phone") or fallback


def find(db, tenant_id: str, user_id: str = "", phone: str = "", select: str = "id") -> dict | None:
    """Read-only: the lead with this WhatsApp ID, else the one with this phone (hidden leads included)."""
    return ((_find(db, tenant_id, "wa_user_id", user_id, select) if user_id else None)
            or (_find(db, tenant_id, "phone", phone, select) if phone else None))


def _find(db, tenant_id: str, column: str, value: str, select: str = _IDENTITY) -> dict | None:
    """Hidden (soft-deleted) leads count too: the webhook revives a lead that writes again, and the unique
    WhatsApp ID index covers them. A joined lead has no WhatsApp ID, so it is never found by one."""
    rows = (db.table("leads").select(select).eq(column, value).eq("tenant_id", tenant_id)
            .limit(1).execute()).data or []
    return rows[0] if rows else None


def _save(db, tenant_id: str, lead: dict, user_id: str = "", username: str = "", phone: str = "") -> None:
    """Writes what is new about this lead; reads and changes `lead` in place. Never takes an ID another lead
    holds (that case is a join, decided by the callers)."""
    changes = {}
    if user_id and lead.get("wa_user_id") != user_id:
        changes["wa_user_id"] = user_id
    if username and lead.get("wa_username") != username:
        changes["wa_username"] = username
    if phone and not lead.get("phone"):
        changes["phone"] = phone
    if not changes:
        return
    try:
        db.table("leads").update(changes).eq("id", lead["id"]).eq("tenant_id", tenant_id).execute()
        lead.update(changes)
    except Exception as e:  # a race on the unique ID or phone: the next webhook settles it
        logger.warning("wa_identity: could not save %s on lead %s: %s", sorted(changes), lead["id"], type(e).__name__)


def join(db, tenant_id: str, from_id: str, into_id: str) -> bool:
    """Joins the phoneless lead `from_id` into the older lead `into_id` (see the module docstring). False when
    the join failed: logged, and the caller carries on with the older lead, so the customer's message is
    never lost over it (the next message tries again)."""
    try:
        result = db.rpc("join_wa_lead", {"p_tenant": tenant_id, "p_from": from_id, "p_into": into_id}).execute()
    except Exception as e:
        logger.error("wa_identity: joining lead %s into %s failed: %s", from_id, into_id, type(e).__name__)
        return False
    left = list((result.data or {}).get("left_behind") or [])
    logger.info("wa_identity: joined lead %s into %s (left behind: %s)", from_id, into_id, left or "nothing")
    if not left:
        return True
    words = list(dict.fromkeys(_TABLE_WORDS.get(t, t.replace("_", " ")) for t in left))
    db.table("lead_notes").insert({
        "tenant_id": tenant_id,
        "lead_id": into_id,
        "content": ("This customer also wrote from WhatsApp without a phone number, which made a second lead. "
                    f"Its chat is now here. That lead still has: {', '.join(words)}. Check them."),
        "structured": {"kind": "whatsapp_join", "from_lead_id": from_id, "left_behind": left},
        "is_pinned": True,
    }).execute()
    return True


def resolve_lead(db, tenant_id: str, sender: WaSender, select: str) -> dict | None:
    """The lead this sender is, or None for a new person. WhatsApp ID first, then phone; what is new is saved,
    and a phoneless ID-lead meeting a phone-lead is joined into it. Returns the row with `select` columns
    plus phone / wa_user_id / wa_username."""
    cols = ",".join(dict.fromkeys([c.strip() for c in select.split(",")] + _IDENTITY.split(",")))
    by_id = _find(db, tenant_id, "wa_user_id", sender.user_id, cols) if sender.user_id else None
    # The phone is looked up only when it can change the answer: no ID-lead, or one with no phone yet.
    need_phone = sender.phone and not (by_id and by_id.get("phone"))
    by_phone = _find(db, tenant_id, "phone", sender.phone, cols) if need_phone else None
    if by_id and by_phone and by_id["id"] != by_phone["id"]:
        if by_id.get("phone"):
            logger.warning("wa_identity: WhatsApp ID and phone point at two leads with phones (%s, %s); using the ID",
                           by_id["id"], by_phone["id"])
            return by_id
        if join(db, tenant_id, by_id["id"], by_phone["id"]):
            by_phone["wa_user_id"] = sender.user_id
            _save(db, tenant_id, by_phone, username=sender.username)
        return by_phone
    lead = by_id or by_phone
    if lead:
        _save(db, tenant_id, lead, sender.user_id, sender.username, sender.phone)
    return lead


def attach(db, tenant_id: str, lead_id: str, user_id: str, username: str = "", phone: str = "") -> str:
    """A known lead's WhatsApp ID (from a status update) or shared phone (from "Share my number"). Joins when
    the ID sits on a phoneless lead, or the phone on an older lead. Returns the id of the lead that stays."""
    user_id = user_id if is_bsuid(user_id) else ""
    if not user_id and not phone:
        return lead_id
    lead = _find(db, tenant_id, "id", lead_id, _IDENTITY)
    if not lead:
        return lead_id
    if user_id and lead.get("wa_user_id") != user_id:
        other = _find(db, tenant_id, "wa_user_id", user_id)
        if other and other["id"] != lead["id"]:
            if not other.get("phone") and lead.get("phone"):
                if join(db, tenant_id, other["id"], lead["id"]):
                    lead["wa_user_id"] = user_id
            else:
                logger.warning("wa_identity: WhatsApp ID already on lead %s, not moved to %s", other["id"], lead["id"])
            user_id = ""
    if phone and not lead.get("phone"):
        other = _find(db, tenant_id, "phone", phone)
        if other and other["id"] != lead["id"]:
            return other["id"] if join(db, tenant_id, lead["id"], other["id"]) else lead["id"]
    _save(db, tenant_id, lead, user_id, username, phone)
    return lead["id"]


def link_from_status(db, tenant_id: str, lead_id: str, user_id: str) -> None:
    """A delivered message's WhatsApp ID onto its lead: one write and no read, since every broadcast brings
    thousands of these, and a no-op once the lead has an ID. Only when another lead already holds the ID
    (a phoneless lead for the same person) does it fall back to attach, which joins them."""
    if not is_bsuid(user_id) or not lead_id or (tenant_id, lead_id) in _LINKED:
        return
    try:
        (db.table("leads").update({"wa_user_id": user_id}).eq("id", lead_id).eq("tenant_id", tenant_id)
         .is_("wa_user_id", "null").execute())
        if len(_LINKED) >= _LINKED_MAX:
            _LINKED.clear()
        _LINKED.add((tenant_id, lead_id))
    except Exception as e:
        if is_unique_violation(e):
            attach(db, tenant_id, lead_id, user_id)
        else:
            logger.warning("wa_identity: could not link WhatsApp ID to lead %s: %s", lead_id, type(e).__name__)


def shared_phone(msg: dict) -> str:
    """The sender's own number from WhatsApp's "Share my number" reply, else "". Only origin
    "contact_request" counts, and only WhatsApp's verified wa_id: a forwarded contact card (origin "other")
    or the free-text number is never taken as the lead's phone."""
    contacts = msg.get("contacts") or []
    if not contacts or not isinstance(contacts[0], dict) or contacts[0].get("origin") != "contact_request":
        return ""
    for p in contacts[0].get("phones") or []:
        wa_id = str((p or {}).get("wa_id") or "").strip()
        if wa_id.lstrip("+").isdigit():
            return _plus(wa_id)
    return ""


def apply_id_change(db, tenant_id: str, system: dict) -> None:
    """A `user_changed_number` / `user_changed_user_id` system message: the same lead takes the new WhatsApp
    ID, and the new phone when Meta shares it and no other lead holds it."""
    new_id = str(system.get("user_id") or "").strip()
    previous = str(system.get("previous_user_id") or "").strip()
    if not is_bsuid(new_id) or not is_bsuid(previous):
        return
    lead = _find(db, tenant_id, "wa_user_id", previous)
    if not lead:
        return
    if _find(db, tenant_id, "wa_user_id", new_id):
        logger.warning("wa_identity: new WhatsApp ID already on another lead; lead %s keeps its old one", lead["id"])
        new_id = ""
    new_phone = _plus(system.get("wa_id"))
    changes = {"wa_user_id": new_id} if new_id else {}
    if new_phone and new_phone != lead.get("phone"):
        if _find(db, tenant_id, "phone", new_phone):
            logger.warning("wa_identity: lead %s changed number to one another lead has; phone left as it was", lead["id"])
        else:
            changes["phone"] = new_phone
    if changes:
        db.table("leads").update(changes).eq("id", lead["id"]).eq("tenant_id", tenant_id).execute()
        logger.info("wa_identity: lead %s changed %s", lead["id"], sorted(changes))
