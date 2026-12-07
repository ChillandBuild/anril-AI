"""Businesses on one number: which business a lead belongs to and what that lets the AI see.

A tenant may run 2-10 business lines on one WhatsApp number. The feature is on only when
business_lines_enabled = "true" AND the tenant has >= 2 active lines; otherwise every rule here
lets everything through, so a one-business tenant behaves exactly as before.
A row (knowledge, package, teach item...) with business_line_id None is Shared: every business
sees it. A lead who has not picked a business yet sees Shared rows only.
"""
import re
import unicodedata
from datetime import datetime, timezone
from typing import Callable, NamedTuple, Optional
from uuid import UUID

from fastapi import HTTPException

from app import config_dynamic

MAX_LINES = 10
MAX_ASKS = 2   # how many times the AI asks "which business?" before it stops asking


def column_missing(error: Exception) -> bool:
    """True when a database error is PostgREST saying business_line_id does not exist yet
    (migration 369 not applied). Anything else (a timeout, a dropped connection) is NOT that:
    treating it as "no business" would turn a business's private file into a Shared one."""
    return "business_line_id" in str(error)


def active_line_id_or_400(db, tenant_id: str, value, stored: Optional[Callable[[], Optional[str]]] = None
                          ) -> Optional[str]:
    """The save routes' check for a business label: None for Shared (missing or empty); else the id
    of an active business of this tenant, or HTTP 400.
    stored: reads the row's current label. An archived business of this tenant is accepted only when
    it equals that value (an unchanged save), so a row hidden under an archived business is never
    silently moved to Shared, yet nobody can newly pick an archived business. Read only when needed."""
    if not value:
        return None
    bad = HTTPException(status_code=400, detail="That business wasn't found. Pick one of your active businesses.")
    try:
        line_id = str(UUID(str(value)))
    except ValueError:
        raise bad
    found = (db.table("business_lines").select("id").eq("tenant_id", tenant_id)
             .eq("id", line_id).eq("active", True).limit(1).execute().data)
    if found:
        return line_id
    if stored is not None:
        try:
            current = stored()
        except Exception:
            current = None
        if current and str(current) == line_id and (
                db.table("business_lines").select("id").eq("tenant_id", tenant_id)
                .eq("id", line_id).limit(1).execute().data):
            return line_id
    raise bad


class LineScope(NamedTuple):
    active: bool                  # feature on AND >= 2 active lines
    line_id: Optional[str]        # the lead's business, None = not picked
    line: Optional[dict]          # the business_lines row (name, about)
    ask: bool = True              # unpicked: may the AI ask "which one?" (False for leads from before the switch-on)


def active_lines(db, tenant_id: str) -> list[dict]:
    """The tenant's active businesses, in display order."""
    rows = (db.table("business_lines").select("*")
            .eq("tenant_id", tenant_id).eq("active", True)
            .order("position").order("name").execute().data or [])
    return rows


def _enabled(tenant_id: str) -> bool:
    return (config_dynamic.get_setting("business_lines_enabled", tenant_id=tenant_id) or "").strip().lower() == "true"


def is_active(db, tenant_id: str) -> bool:
    return _enabled(tenant_id) and len(active_lines(db, tenant_id)) >= 2


def scope_for_lead(db, tenant_id: str, lead_id: str) -> LineScope:
    lines = active_lines(db, tenant_id) if _enabled(tenant_id) else []
    if len(lines) < 2:
        return LineScope(False, None, None)
    lead = (db.table("leads").select("business_line_id,created_at")
            .eq("tenant_id", tenant_id).eq("id", lead_id).limit(1).execute().data or [None])[0] or {}
    wanted = lead.get("business_line_id")
    # A line that was archived (or belongs to another tenant) counts as not picked.
    line = next((r for r in lines if wanted and r.get("id") == wanted), None)
    if line:
        return LineScope(True, line["id"], line)
    return LineScope(True, None, None, ask=_joined_after_switch_on(tenant_id, lead))


def allows(scope: LineScope, row_line_id: Optional[str]) -> bool:
    if not scope.active or row_line_id is None:
        return True
    return row_line_id == scope.line_id


def filter_packages(packages: list[dict], scope: LineScope) -> list[dict]:
    """Keeps the top-level package nodes this lead may see (no business_line_id = Shared)."""
    return [p for p in packages if allows(scope, p.get("business_line_id"))]


def scoped_config(config: dict, scope: Optional[LineScope]) -> dict:
    """The intake config with its top-level packages cut down to this lead's business (and Shared).
    Anything else (scope off or None, no packages configured) returns the very same dict."""
    if scope is None or not scope.active or not config.get("packages"):
        return config
    return {**config, "packages": filter_packages(config["packages"], scope)}


def prompt_block(db, tenant_id: str, scope: Optional[LineScope]) -> str:
    """The reply-prompt text that pins the AI to one business. "" when the feature is off."""
    if scope is None or not scope.active:
        return ""
    if scope.line:
        name = (scope.line.get("name") or "").strip()
        about = (scope.line.get("about") or "").strip()
        return (f"\n\nYOU ARE ANSWERING FOR: {name}\n{about}\n"
                f"Only talk about {name}. If the customer asks about another of our businesses, "
                "tell them we also offer it and that you can help with it.")
    try:
        names = ", ".join(ln["name"] for ln in active_lines(db, tenant_id))
    except Exception:
        return ""   # a failed read costs the "which one?" line, never the reply
    if not scope.ask:   # a lead from before the switch-on: never interrupted with "which one?"
        return (f"\n\nTHIS NUMBER SERVES: {names}. Answer only from the shared details above. Do not ask "
                "the customer which one they need; if they name one, help with it.")
    return (f"\n\nTHIS NUMBER SERVES: {names}. The customer has not picked one yet: answer only from "
            "the shared details above and ask which one they need.")


def _is_word_char(ch: str) -> bool:
    """Letters, combining marks (Tamil vowel signs are Mn/Mc, which \\w misses) and digits."""
    return ch == "_" or unicodedata.category(ch)[0] in "LMN"


def _name_in_text(name: str, text: str) -> bool:
    """True when `name` appears in `text` as whole words: case-insensitive, any run of
    whitespace between its words, and not glued to a letter, mark or digit on either side."""
    pattern = r"\s+".join(re.escape(word) for word in name.split())
    for m in re.finditer(pattern, text, re.I):
        before = text[m.start() - 1] if m.start() > 0 else ""
        after = text[m.end()] if m.end() < len(text) else ""
        if not (before and _is_word_char(before)) and not (after and _is_word_char(after)):
            return True
    return False


def match_by_text(lines: list[dict], text: str) -> Optional[dict]:
    """The one business whose name appears in `text` as whole words, case-insensitive.
    None when no name appears or when the hits are ambiguous. Nested names are not ambiguous:
    "Astro" and "Astro books" both hit "astro books price" and the longer one wins, but only
    when its name contains every other hit's name."""
    hits = [ln for ln in lines
            if (ln.get("name") or "").strip() and _name_in_text(ln["name"].strip(), text or "")]
    if len(hits) <= 1:
        return hits[0] if hits else None
    norm = {id(h): " ".join(h["name"].lower().split()) for h in hits}
    for h in hits:
        if all(norm[id(o)] != norm[id(h)] and norm[id(o)] in norm[id(h)] for o in hits if o is not h):
            return h
    return None


def set_lead_line(db, tenant_id: str, lead_id: str, line_id: Optional[str]) -> None:
    """Puts a lead on a business (None clears it). The business must be an active one of the tenant."""
    if line_id is not None:
        owned = (db.table("business_lines").select("id")
                 .eq("tenant_id", tenant_id).eq("id", line_id).eq("active", True).limit(1).execute().data)
        if not owned:
            raise ValueError("That business wasn't found. Pick one of your active businesses.")
    db.table("leads").update({"business_line_id": line_id}).eq("tenant_id", tenant_id).eq("id", lead_id).execute()


def claim_by_text(db, tenant_id: str, lead_id: str, scope: LineScope, text: str) -> LineScope:
    """A lead with no business who names one in words is put on it, and the scope for THIS reply
    becomes that business. Channels without a picker (Instagram, Facebook, Telegram) rely on this.
    Feature off or a business already picked: the very same scope back, no query."""
    if not scope.active or scope.line_id is not None:
        return scope
    lines = active_lines(db, tenant_id) if _enabled(tenant_id) else []
    if len(lines) < 2:
        return scope
    line = match_by_text(lines, text or "")
    if not line:
        return scope
    set_lead_line(db, tenant_id, lead_id, line["id"])
    return LineScope(True, line["id"], line)


PICK_PREFIX = "svc:"   # the id on each picker button / list row: "svc:<business line id>"
PICKER_SOURCE = "business_picker"   # messages.reply_source of a sent picker
ENABLED_AT_KEY = "business_lines_enabled_at"   # when the owner last switched the feature on (ISO, UTC)


def _when(value) -> Optional[datetime]:
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00")) if value else None
    except ValueError:
        return None
    return when.replace(tzinfo=timezone.utc) if when and when.tzinfo is None else when   # naive = UTC


def _joined_after_switch_on(tenant_id: str, lead: dict) -> bool:
    """Only leads created after the feature was switched on get the picker: a lead already mid-chat
    is never interrupted by it (Prem, 2026-12-04). No stamp (switched on before stamps existed) or an
    unreadable date: allowed, so the picker never silently stops working."""
    switched_on = _when(config_dynamic.get_setting(ENABLED_AT_KEY, tenant_id=tenant_id))
    created = _when(lead.get("created_at"))
    if switched_on is None or created is None:
        return True
    return created >= switched_on

# A message made only of these (or of no words at all, e.g. an emoji) is a hello, not a question.
_HELLO_WORDS = frozenset({
    "hi", "hii", "hiii", "hello", "helo", "hlo", "hey", "hai", "haai", "vanakkam", "வணக்கம்",
    "namaskaram", "namaste", "good", "morning", "evening", "afternoon", "sir", "madam", "anna",
    "bro", "akka", "ji",
})


def feature_on(tenant_id: str) -> bool:
    """The setting alone (cached, no table read): the cheap first check on every inbound message."""
    return _enabled(tenant_id)


class Route(NamedTuple):
    action: str                   # "none" | "send_picker" | "picked"
    line: Optional[dict]          # the business picked or matched
    replay_text: Optional[str]    # after a tap: the earlier question the AI should now answer


_NONE = Route("none", None, None)


def _only_hello(text: str) -> bool:
    tokens = set(re.findall(r"[\w\u0B80-\u0BFF]+", (text or "").lower()))
    return tokens <= _HELLO_WORDS


def _campaign_line(db, tenant_id: str, lead_id: str, lines: list[dict]) -> Optional[dict]:
    """The business of the campaign the lead most recently engaged with, if that campaign has one."""
    rows = (db.table("lead_tag_interest").select("tag_id").eq("tenant_id", tenant_id).eq("lead_id", lead_id)
            .order("last_seen", desc=True).limit(1).execute().data or [])
    if not rows or not rows[0].get("tag_id"):
        return None
    tag = (db.table("broadcast_tags").select("business_line_id")
           .eq("tenant_id", tenant_id).eq("id", rows[0]["tag_id"]).limit(1).execute().data or [None])[0]
    wanted = (tag or {}).get("business_line_id")
    return next((ln for ln in lines if wanted and ln.get("id") == wanted), None)


def _last_outbound(db, tenant_id: str, lead_id: str) -> dict:
    rows = (db.table("messages").select("reply_source,created_at")
            .eq("tenant_id", tenant_id).eq("lead_id", lead_id).eq("direction", "outbound")
            .order("created_at", desc=True).limit(1).execute().data or [])
    return rows[0] if rows else {}


def _earlier_question(db, tenant_id: str, lead_id: str) -> Optional[str]:
    """What the lead asked just before the picker interrupted them: their latest typed message sent
    before the latest picker (not a tap, not a photo, not a bare hello). None when they only said hi."""
    picker = (db.table("messages").select("created_at")
              .eq("tenant_id", tenant_id).eq("lead_id", lead_id).eq("reply_source", PICKER_SOURCE)
              .order("created_at", desc=True).limit(1).execute().data or [])
    q = (db.table("messages").select("content,interactive_id,media_type")
         .eq("tenant_id", tenant_id).eq("lead_id", lead_id).eq("direction", "inbound"))
    if picker and picker[0].get("created_at"):
        q = q.lt("created_at", picker[0]["created_at"])
    for row in q.order("created_at", desc=True).limit(10).execute().data or []:
        if row.get("interactive_id") or row.get("media_type"):
            continue
        text = (row.get("content") or "").strip()
        if text:
            return None if _only_hello(text) else text
    return None


def mark_asked(db, tenant_id: str, lead_id: str) -> None:
    """Counts one sent picker against MAX_ASKS (called only after a successful send)."""
    lead = (db.table("leads").select("business_line_asks").eq("tenant_id", tenant_id).eq("id", lead_id)
            .limit(1).execute().data or [None])[0] or {}
    db.table("leads").update({"business_line_asks": int(lead.get("business_line_asks") or 0) + 1}) \
        .eq("tenant_id", tenant_id).eq("id", lead_id).execute()


def route_inbound(db, tenant_id: str, lead_id: str, text: str, interactive_id: Optional[str]) -> Route:
    """What the inbound message means for the lead's business, in this order:
    a picker tap on an active business saves the pick; a lead who already has a business, came from
    a campaign of one, or named one in words goes straight to the AI; otherwise the picker, at most
    MAX_ASKS times and never twice in a row (a quick "Hi" then a question gets one picker, and the
    question goes to the AI on Shared knowledge while the picker is still on screen)."""
    lines = active_lines(db, tenant_id) if _enabled(tenant_id) else []
    if len(lines) < 2:
        return _NONE
    if interactive_id and interactive_id.startswith(PICK_PREFIX):
        wanted = interactive_id[len(PICK_PREFIX):]
        line = next((ln for ln in lines if ln.get("id") == wanted), None)
        if line:   # an archived or unknown business is treated as no tap
            set_lead_line(db, tenant_id, lead_id, line["id"])
            return Route("picked", line, _earlier_question(db, tenant_id, lead_id))
    lead = (db.table("leads").select("business_line_id,business_line_asks,created_at")
            .eq("tenant_id", tenant_id).eq("id", lead_id).limit(1).execute().data or [None])[0] or {}
    if any(ln.get("id") == lead.get("business_line_id") for ln in lines):
        return _NONE
    line = _campaign_line(db, tenant_id, lead_id, lines) or match_by_text(lines, text or "")
    if line:
        set_lead_line(db, tenant_id, lead_id, line["id"])
        return _NONE
    if int(lead.get("business_line_asks") or 0) >= MAX_ASKS:
        return _NONE
    if not _joined_after_switch_on(tenant_id, lead):
        return _NONE
    if _last_outbound(db, tenant_id, lead_id).get("reply_source") == PICKER_SOURCE:
        return _NONE
    return Route("send_picker", None, None)
