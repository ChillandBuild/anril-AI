"""v9.2 wave 4 P97 Leads to call: self-filling call lists, built from the leads and calls we already hold.

A lead appears only in the FIRST list it matches (order below). Nothing is stored and nothing is sent: the
lists are queries, and "give list" only changes assigned_to (Assignment Log rows, like Move leads).
Who sees what: assigned leads only for people in `visible_callers`; unassigned leads only for someone with
team.view and no team scope. Numbers go through `phone_mask_for`.
"""
import logging
import re
from datetime import datetime, timedelta, timezone

from app.dependencies.tenant import _has_permission
from app.services.call_iq_reports import _name, _parse, visible_callers
from app.services.call_rules import phone_mask_for
from app.services.call_teams import caller_scope
from app.services.call_wrapup import CLOSED_LEAD_STATUSES
from app.services.reports_common import chunks, paged

logger = logging.getLogger(__name__)

ROWS_SHOWN = 20
HOT_CHAT_WAIT = timedelta(minutes=15)
MISSED_WINDOW = timedelta(days=7)
FORMS_WINDOW = timedelta(days=30)
QUIET_AFTER = timedelta(days=30)
# Cost bounds. Uploaded leads older than this that were never called do not show on Uploaded lists, and
# only calls from this window count as history (a lead whose only calls are older looks never called).
UPLOAD_WINDOW = timedelta(days=90)
CALL_HISTORY = timedelta(days=90)
FORM_SOURCES = ("instagram", "facebook", "meta_form", "website")
NO_CONNECT_MANUAL = ("not_picked", "busy", "switched_off")
GIVE_METHOD = "give_list"

LISTS = (
    {"key": "hot_chats", "label": "Hot from chats, not called in 15 min", "kind": "fills_itself"},
    {"key": "missed", "label": "Missed calls", "kind": "fills_itself"},
    {"key": "forms", "label": "Instagram / Facebook / website forms", "kind": "fills_itself"},
    {"key": "uploads", "label": "Uploaded lists", "kind": "upload"},
    {"key": "gone_quiet", "label": "Gone quiet 30 days", "kind": "fills_itself"},
)
LIST_KEYS = tuple(item["key"] for item in LISTS)
_LEAD_COLS = ("id,name,phone,assigned_to,source,call_status,segment,score,created_at,last_inbound_at,"
              "deleted_at,archived_at,do_not_call,opted_out,converted_at,lost_at,blocked_at")


def _digits(phone) -> str:
    return re.sub(r"\D", "", str(phone or ""))


def _clean(lead: dict) -> bool:
    """False for a lead nobody should be phoning: deleted, archived, Do not call, said stop, won, lost, closed."""
    from app.services.caller_leave import still_open

    if any(lead.get(k) for k in ("deleted_at", "archived_at", "converted_at", "lost_at", "blocked_at")):
        return False
    if lead.get("do_not_call") or lead.get("opted_out") or lead.get("segment") == "D":
        return False
    return still_open(lead) and lead.get("call_status") not in CLOSED_LEAD_STATUSES


def _no_connect(call: dict) -> bool:
    if call.get("manual_status") == "connected":
        return False
    return call.get("status") == "no_answer" or call.get("manual_status") in NO_CONNECT_MANUAL


def classify(lead: dict, calls: list[dict], now: datetime) -> tuple[str, datetime | None] | None:
    """(list key, waiting since) for the first list this lead matches, else None. `calls` = all its calls."""
    created = _parse(lead.get("created_at"))
    stamps = [t for t in (_parse(c.get("created_at")) for c in calls) if t]
    last_call = max(stamps) if stamps else None
    status, source = lead.get("call_status"), lead.get("source")

    if status == "hot" and source == "whatsapp" and created and now - created >= HOT_CHAT_WAIT and not calls:
        return "hot_chats", created
    if calls and last_call and now - last_call <= MISSED_WINDOW:
        latest = max(calls, key=lambda c: _parse(c.get("created_at")) or datetime.min.replace(tzinfo=timezone.utc))
        if _no_connect(latest):
            return "missed", last_call
    if source in FORM_SOURCES and not calls and created and now - created <= FORMS_WINDOW:
        return "forms", created
    if source == "upload" and not calls and created and now - created <= UPLOAD_WINDOW:
        return "uploads", created
    inbound = _parse(lead.get("last_inbound_at"))
    if (status in ("hot", "warm") and inbound and now - inbound >= QUIET_AFTER
            and not (last_call and now - last_call < QUIET_AFTER)):
        return "gone_quiet", inbound
    return None


def _candidates(db, tenant_id: str, assigned_ids: list[str] | None, now: datetime) -> dict[str, dict]:
    """Open leads that could be on a list (by source, or hot / warm) plus leads with a call in the last 7 days.
    `assigned_ids` limits to those holders (a person who sees only part of the team); None = everyone."""
    from app.services.caller_leave import open_leads_filter

    def base():
        q = open_leads_filter(db.table("leads").select(_LEAD_COLS).eq("tenant_id", tenant_id))
        return q.is_("archived_at", "null").is_("lost_at", "null")

    scopes = [None] if assigned_ids is None else list(chunks(assigned_ids))
    found: dict[str, dict] = {}
    for part in scopes:
        def restrict(q, part=part):
            return q if part is None else q.in_("assigned_to", part)
        for rows in (
            paged(lambda: restrict(base()).in_("source", list(FORM_SOURCES))
                  .gte("created_at", (now - FORMS_WINDOW).isoformat())),
            paged(lambda: restrict(base()).eq("source", "upload")
                  .gte("created_at", (now - UPLOAD_WINDOW).isoformat())),
            paged(lambda: restrict(base()).in_("call_status", ["hot", "warm"])),
        ):
            for r in rows:
                found[str(r["id"])] = r
    return found


def _recent_missed_ids(db, tenant_id: str, now: datetime) -> set[str]:
    rows = paged(lambda: (
        db.table("call_logs").select("lead_id,status,manual_status,created_at").eq("tenant_id", tenant_id)
        .not_.is_("lead_id", "null").gte("created_at", (now - MISSED_WINDOW).isoformat())
    ))
    latest: dict[str, dict] = {}
    for r in rows:
        lid = str(r["lead_id"])
        if lid not in latest or (r.get("created_at") or "") > (latest[lid].get("created_at") or ""):
            latest[lid] = r
    return {lid for lid, r in latest.items() if _no_connect(r)}


def _calls_by_lead(db, tenant_id: str, lead_ids: list[str], now: datetime) -> dict[str, list[dict]]:
    """Each lead's calls from the last CALL_HISTORY days (older calls are not read)."""
    out: dict[str, list[dict]] = {}
    since = (now - CALL_HISTORY).isoformat()
    for part in chunks(sorted(set(lead_ids))):
        for r in paged(lambda part=part: (
            db.table("call_logs").select("lead_id,status,manual_status,created_at")
            .eq("tenant_id", tenant_id).in_("lead_id", part).gte("created_at", since)
        )):
            out.setdefault(str(r["lead_id"]), []).append(r)
    return out


def _languages(db, tenant_id: str, lead_ids: list[str], now: datetime) -> dict[str, str]:
    """{lead_id: latest preferred_language set on any of its calls in the last CALL_HISTORY days}."""
    best: dict[str, tuple[str, str]] = {}
    since = (now - CALL_HISTORY).isoformat()
    for part in chunks(sorted(set(lead_ids))):
        for r in paged(lambda part=part: (
            db.table("call_logs").select("lead_id,preferred_language,created_at").eq("tenant_id", tenant_id)
            .in_("lead_id", part).not_.is_("preferred_language", "null").gte("created_at", since)
        )):
            lid, at = str(r["lead_id"]), r.get("created_at") or ""
            if r.get("preferred_language") and (lid not in best or at > best[lid][0]):
                best[lid] = (at, r["preferred_language"])
    return {lid: lang for lid, (_, lang) in best.items()}


def _build(db, ctx: dict, now: datetime) -> tuple[dict[str, list[dict]], list[dict]]:
    """({list key: [lead rows with 'since', oldest first]}, visible callers). Every lead a person may see."""
    tenant_id = ctx["tenant_id"]
    callers = visible_callers(db, ctx)
    visible = {str(c["id"]) for c in callers}
    sees_unassigned = _has_permission(ctx, "team.view") and caller_scope(db, ctx) is None
    members: dict[str, list[dict]] = {key: [] for key in LIST_KEYS}
    if not visible and not sees_unassigned:
        return members, callers

    # Everyone who sees the whole business reads without a filter; otherwise only the people they may see.
    found = _candidates(db, tenant_id, None if sees_unassigned else sorted(visible), now)
    missed_ids = _recent_missed_ids(db, tenant_id, now)
    extra = [i for i in missed_ids if i not in found]
    for part in chunks(extra):
        for r in db.table("leads").select(_LEAD_COLS).eq("tenant_id", tenant_id).in_("id", part).execute().data or []:
            found[str(r["id"])] = r

    pool = []
    for lead in found.values():
        holder = str(lead["assigned_to"]) if lead.get("assigned_to") else None
        if (holder in visible if holder else sees_unassigned) and _clean(lead):
            pool.append(lead)
    # The same number twice: keep the newest lead.
    newest: dict[str, dict] = {}
    for lead in pool:
        key = _digits(lead.get("phone")) or f"id:{lead['id']}"
        if key not in newest or (lead.get("created_at") or "") > (newest[key].get("created_at") or ""):
            newest[key] = lead
    pool = list(newest.values())

    calls = _calls_by_lead(db, tenant_id, [str(ld["id"]) for ld in pool], now)
    for lead in pool:
        hit = classify(lead, calls.get(str(lead["id"]), []), now)
        if hit:
            members[hit[0]].append({**lead, "since": hit[1]})
    floor = datetime.min.replace(tzinfo=timezone.utc)
    for rows in members.values():
        rows.sort(key=lambda r: (r["since"] or floor, str(r["id"])))
    return members, callers


def leads_to_call(db, ctx: dict, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    tenant_id = ctx["tenant_id"]
    members, callers = _build(db, ctx, now)
    names = {str(c["id"]): _name(c) for c in callers}
    mask = phone_mask_for(db, tenant_id, ctx)
    shown = {key: rows[:ROWS_SHOWN] for key, rows in members.items()}
    language = _languages(db, tenant_id, [str(r["id"]) for rows in shown.values() for r in rows], now)
    lists = []
    for item in LISTS:
        rows = members[item["key"]]
        held: dict[str, int] = {}
        unassigned = 0
        for r in rows:
            if r.get("assigned_to"):
                held[str(r["assigned_to"])] = held.get(str(r["assigned_to"]), 0) + 1
            else:
                unassigned += 1
        lists.append({
            **item, "count": len(rows), "unassigned": unassigned,
            "given_to": [{"caller_id": cid, "name": names.get(cid, "Unnamed"), "count": n}
                         for cid, n in sorted(held.items(), key=lambda kv: (-kv[1], names.get(kv[0], "")))],
            "rows": [{
                "lead_id": r["id"], "name": (r.get("name") or "").strip() or None,
                "phone": mask(r["phone"]) if mask and r.get("phone") else (r.get("phone") or ""),
                "caller_id": str(r["assigned_to"]) if r.get("assigned_to") else None,
                "caller_name": names.get(str(r.get("assigned_to"))) if r.get("assigned_to") else None,
                "language": language.get(str(r["id"]), "Any"),
                "waiting_since": r["since"].isoformat() if r["since"] else None,
            } for r in shown[item["key"]]],
        })
    return {"lists": lists, "as_of": now.isoformat()}


def give_list(db, ctx: dict, key: str, to_caller_id: str | None, allowed: set[str] | None,
              now: datetime | None = None, on_moved=None) -> dict:
    """Hand every lead of one list (the ones nobody holds too) to one chosen person, or share them evenly.

    Same rules as Move leads: receivers are active telecallers not on leave (and inside `allowed`, a Team
    leader's scope); only rows still with the owner we read move, so a lead someone just claimed stays
    put; one Assignment Log row per lead. "Share evenly" leaves a lead with its holder when the holder is
    an eligible receiver; only unassigned leads and leads of people who cannot take leads are dealt. At most
    MAX_MOVE leads move per call ("capped": true). `on_moved(result)` runs once, even if a later chunk fails.
    Returns {"moved", "to": [{"name", "count"}], "no_one_free", "capped", "kept"} (kept = leads left with
    their holder). Only changes assigned_to: sends nothing.
    """
    from app.services.caller_leave import MAX_MOVE, _targets, apply_moves, today_ist

    now = now or datetime.now(timezone.utc)
    tenant_id = ctx["tenant_id"]
    members, callers = _build(db, ctx, now)
    leads = members[key]
    capped = len(leads) > MAX_MOVE
    leads = leads[:MAX_MOVE]
    names = {str(c["id"]): _name(c) for c in callers}
    targets = _targets(db, tenant_id, "", today_ist(now))
    if to_caller_id is not None:
        targets = [t for t in targets if str(t["id"]) == str(to_caller_id)]
    if allowed is not None:
        targets = [t for t in targets if str(t["id"]) in allowed]
    if not targets:
        return {"moved": 0, "to": [], "no_one_free": True, "capped": False, "kept": 0}

    # (target, previous owner) -> leads; a lead already with its target stays where it is.
    plan: dict[tuple[str, str | None], list[dict]] = {}
    receivers = {str(t["id"]) for t in targets}
    dealt = 0
    for lead in leads:
        owner = str(lead["assigned_to"]) if lead.get("assigned_to") else None
        if to_caller_id is None and owner in receivers:
            continue  # share evenly never reshuffles a lead between people who can take leads
        target = targets[dealt % len(targets)]
        dealt += 1
        if owner == str(target["id"]):
            continue
        plan.setdefault((str(target["id"]), owner), []).append(lead)

    # kept = leads left where they are because their holder may already take them (or is the chosen person)
    kept = len(leads) - sum(len(batch) for batch in plan.values())
    result = apply_moves(
        db, tenant_id, plan, {str(t["id"]): t for t in targets}, names,
        method=GIVE_METHOD, reason=f"list_{key}", capped=capped, on_moved=on_moved,
    )
    return {**result, "kept": kept}
