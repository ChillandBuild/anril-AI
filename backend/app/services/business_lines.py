"""Businesses on one number: which business a lead belongs to and what that lets the AI see.

A tenant may run 2-10 business lines on one WhatsApp number. The feature is on only when
business_lines_enabled = "true" AND the tenant has >= 2 active lines; otherwise every rule here
lets everything through, so a one-business tenant behaves exactly as before.
A row (knowledge, package, teach item...) with business_line_id None is Shared: every business
sees it. A lead who has not picked a business yet sees Shared rows only.
"""
import re
import unicodedata
from typing import NamedTuple, Optional

from app import config_dynamic

MAX_LINES = 10
MAX_ASKS = 2   # how many times the AI asks "which business?" before it stops asking


class LineScope(NamedTuple):
    active: bool                  # feature on AND >= 2 active lines
    line_id: Optional[str]        # the lead's business, None = not picked
    line: Optional[dict]          # the business_lines row (name, about)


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
    lead = (db.table("leads").select("business_line_id")
            .eq("tenant_id", tenant_id).eq("id", lead_id).limit(1).execute().data or [None])[0]
    wanted = (lead or {}).get("business_line_id")
    # A line that was archived (or belongs to another tenant) counts as not picked.
    line = next((r for r in lines if wanted and r.get("id") == wanted), None)
    return LineScope(True, line["id"] if line else None, line)


def allows(scope: LineScope, row_line_id: Optional[str]) -> bool:
    if not scope.active or row_line_id is None:
        return True
    return row_line_id == scope.line_id


def filter_packages(packages: list[dict], scope: LineScope) -> list[dict]:
    """Keeps the top-level package nodes this lead may see (no business_line_id = Shared)."""
    return [p for p in packages if allows(scope, p.get("business_line_id"))]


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
    """Puts a lead on a business (None clears it). The business must belong to the tenant."""
    if line_id is not None:
        owned = (db.table("business_lines").select("id")
                 .eq("tenant_id", tenant_id).eq("id", line_id).limit(1).execute().data)
        if not owned:
            raise ValueError("business line not found for this tenant")
    db.table("leads").update({"business_line_id": line_id}).eq("tenant_id", tenant_id).eq("id", lead_id).execute()


PICK_PREFIX = "svc:"   # the id on each picker button / list row: "svc:<business line id>"


class Route(NamedTuple):
    action: str                   # "none" | "send_picker" | "picked"
    line: Optional[dict]          # the business picked or matched
    replay_text: Optional[str]    # after a tap: the earlier question the AI should now answer


_NONE = Route("none", None, None)


def _campaign_line(db, tenant_id: str, lead_id: str, lines: list[dict]) -> Optional[dict]:
    """The business of the campaign the lead most recently came from, if that campaign has one."""
    rows = (db.table("lead_tag_interest").select("tag_id").eq("lead_id", lead_id)
            .order("created_at", desc=True).limit(1).execute().data or [])
    if not rows or not rows[0].get("tag_id"):
        return None
    tag = (db.table("broadcast_tags").select("business_line_id")
           .eq("tenant_id", tenant_id).eq("id", rows[0]["tag_id"]).limit(1).execute().data or [None])[0]
    wanted = (tag or {}).get("business_line_id")
    return next((ln for ln in lines if wanted and ln.get("id") == wanted), None)


def _earlier_question(db, tenant_id: str, lead_id: str) -> Optional[str]:
    """The lead's latest typed message that is not a tap and not a bare hello: what they asked
    before the picker interrupted them. None when they only said hi."""
    from app.services.intake import classify_non_answer
    rows = (db.table("messages").select("content,interactive_id")
            .eq("tenant_id", tenant_id).eq("lead_id", lead_id).eq("direction", "inbound")
            .order("created_at", desc=True).limit(10).execute().data or [])
    for row in rows:
        if row.get("interactive_id"):
            continue
        text = (row.get("content") or "").strip()
        if text:
            return None if classify_non_answer(text) == "greeting" else text
    return None


def route_inbound(db, tenant_id: str, lead_id: str, text: str, interactive_id: Optional[str]) -> Route:
    """What the inbound message means for the lead's business, in this order:
    a picker tap saves the pick; a lead who already has a business, came from a campaign of one,
    or named one in words goes straight to the AI; otherwise the picker, at most MAX_ASKS times."""
    lines = active_lines(db, tenant_id) if _enabled(tenant_id) else []
    if len(lines) < 2:
        return _NONE
    if interactive_id and interactive_id.startswith(PICK_PREFIX):
        wanted = interactive_id[len(PICK_PREFIX):]
        line = next((ln for ln in lines if ln.get("id") == wanted), None)
        if line:   # an archived or unknown business is treated as no tap
            set_lead_line(db, tenant_id, lead_id, line["id"])
            return Route("picked", line, _earlier_question(db, tenant_id, lead_id))
    lead = (db.table("leads").select("business_line_id,business_line_asks")
            .eq("tenant_id", tenant_id).eq("id", lead_id).limit(1).execute().data or [None])[0] or {}
    if any(ln.get("id") == lead.get("business_line_id") for ln in lines):
        return _NONE
    line = _campaign_line(db, tenant_id, lead_id, lines) or match_by_text(lines, text or "")
    if line:
        set_lead_line(db, tenant_id, lead_id, line["id"])
        return _NONE
    asks = int(lead.get("business_line_asks") or 0)
    if asks < MAX_ASKS:
        db.table("leads").update({"business_line_asks": asks + 1}).eq("tenant_id", tenant_id).eq("id", lead_id).execute()
        return Route("send_picker", None, None)
    return _NONE
