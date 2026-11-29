"""v9.2 #21 Call IQ leave: a telecaller on leave hands their open leads to the others, round robin.

Leave dates live on callers (leave_from, leave_to; migration 321). Each lead that moves is written to the
same Assignment Log the rest of calling uses (lead_stage_events, reason 'moved_for_leave'). Built by agent I-B.
"""
import logging
from datetime import date, datetime, timezone

from app.services.call_rules import now_ist

logger = logging.getLogger(__name__)

MAX_MOVE = 10000
_CHUNK = 200
LEAVE_REASON = "moved_for_leave"


def today_ist(now: datetime | None = None) -> date:
    return now_ist(now).date()


def on_leave(caller: dict, today: date) -> bool:
    """True when `today` falls inside this caller's leave (both ends included)."""
    try:
        start = date.fromisoformat(str(caller.get("leave_from") or "")[:10])
        end = date.fromisoformat(str(caller.get("leave_to") or "")[:10])
    except ValueError:
        return False
    return start <= today <= end


def open_leads_filter(query):
    """The database half of "still being worked": not won, Said stop (segment D), deleted, blocked, Do not
    call or opted out. Pair it with `still_open` for the call_status half."""
    return (
        query.neq("segment", "D")
        .is_("converted_at", "null").is_("deleted_at", "null").is_("blocked_at", "null")
        .neq("do_not_call", True)
        .or_("opted_out.is.null,opted_out.eq.false")
    )


def still_open(row: dict) -> bool:
    from app.services.call_wrapup import CLOSED_LEAD_STATUSES

    return row.get("call_status") not in (*CLOSED_LEAD_STATUSES, "not_interested")


def _open_lead_rows(db, tenant_id: str, caller_id: str) -> list[dict]:
    """Leads still being worked: not won, lost, Said stop, deleted or blocked.

    Reads until it has one more than MAX_MOVE open leads (so the caller can tell it was capped), and never
    more than 2 x MAX_MOVE rows in all."""
    rows: list[dict] = []
    page = 1000  # PostgREST returns at most 1000 rows per request, so read page by page.
    for start in range(0, 2 * MAX_MOVE, page):
        res = open_leads_filter(
            db.table("leads").select("id,segment,score,call_status")
            .eq("tenant_id", tenant_id).eq("assigned_to", caller_id)
        ).order("id").range(start, start + page - 1).execute()
        batch = res.data or []
        rows.extend(r for r in batch if still_open(r))
        if len(batch) < page or len(rows) > MAX_MOVE:
            break
    return rows[:MAX_MOVE + 1]


def _targets(db, tenant_id: str, caller_id: str, today: date) -> list[dict]:
    """The other active telecallers who are not on leave, oldest first."""
    from app.services.assignment import eligible_callers

    leave = {
        r["id"]: r for r in (
            db.table("callers").select("id,leave_from,leave_to").eq("tenant_id", tenant_id).execute().data or []
        )
    }
    return [
        c for c in eligible_callers(db, tenant_id)
        if c["id"] != caller_id and not on_leave(leave.get(c["id"], {}), today)
    ]


def move_open_leads(db, tenant_id: str, from_caller_id: str, *, to_caller_id: str | None = None,
                    lead_ids: list[str] | None = None, method: str, reason: str, allowed: set[str] | None = None,
                    now: datetime | None = None, on_moved=None) -> dict:
    """Hand this person's open leads to one chosen person, or share them evenly (round robin) among the others.

    The receivers are the other active telecallers who are not on leave; `to_caller_id` picks one of them,
    `allowed` (a Team leader's caller_scope) keeps the receivers inside that set, and `lead_ids` moves only
    those open leads. At most MAX_MOVE leads move per call ("capped": true). `on_moved(result)` runs once,
    even if a later chunk fails. Returns {"moved": int, "to": [{"name", "count"}], "no_one_free": bool,
    "capped": bool}; leaves everything where it is when nobody may take the leads. Only changes
    assigned_to: sends nothing.
    """
    today = today_ist(now)
    from_caller_id = str(from_caller_id)
    targets = _targets(db, tenant_id, from_caller_id, today)
    if to_caller_id is not None:
        targets = [t for t in targets if str(t["id"]) == str(to_caller_id)]
    if allowed is not None:
        targets = [t for t in targets if str(t["id"]) in allowed]
    if not targets:
        return {"moved": 0, "to": [], "no_one_free": True, "capped": False}
    leads = _open_lead_rows(db, tenant_id, from_caller_id)
    if lead_ids is not None:
        wanted = {str(i) for i in lead_ids}
        leads = [r for r in leads if str(r["id"]) in wanted]
    if not leads:
        return {"moved": 0, "to": [], "no_one_free": False, "capped": False}
    capped = len(leads) > MAX_MOVE
    leads = leads[:MAX_MOVE]

    me = db.table("callers").select("name").eq("id", from_caller_id).eq("tenant_id", tenant_id).maybe_single().execute()
    my_name = ((me.data if me else None) or {}).get("name")

    plan: dict[tuple[str, str | None], list[dict]] = {(str(t["id"]), from_caller_id): [] for t in targets}
    for i, lead in enumerate(leads):
        plan[(str(targets[i % len(targets)]["id"]), from_caller_id)].append(lead)

    return apply_moves(
        db, tenant_id, plan, {str(t["id"]): t for t in targets}, {from_caller_id: my_name},
        method=method, reason=reason, capped=capped, on_moved=on_moved,
    )


def apply_moves(db, tenant_id: str, plan: dict[tuple[str, str | None], list[dict]], receivers: dict[str, dict],
                owner_names: dict[str, str | None], *, method: str, reason: str, capped: bool = False,
                on_moved=None) -> dict:
    """The one write path for moving leads (Move leads, leave, give a list).

    `plan` maps (receiver id, previous owner id or None for nobody) to leads. Writes in chunks of _CHUNK and
    only rows still with that previous owner move, so a lead someone just claimed stays put. Each chunk's
    Assignment Log rows are written as soon as it moved, so a later failure leaves no unlogged move, and
    `on_moved(result)` runs once when anything moved, even if a later chunk fails (the error is then raised).
    Returns {"moved", "to": [{"name", "count"}], "no_one_free": False, "capped"}.
    """
    totals: dict[str, int] = {}

    def result() -> dict:
        return {
            "moved": sum(totals.values()),
            "to": [{"name": receivers[t].get("name") or "Telecaller", "count": n} for t, n in totals.items()],
            "no_one_free": False, "capped": capped,
        }

    try:
        for (target_id, owner), batch in plan.items():
            for start in range(0, len(batch), _CHUNK):
                chunk = batch[start:start + _CHUNK]
                q = db.table("leads").update({"assigned_to": target_id}).eq("tenant_id", tenant_id)
                q = q.eq("assigned_to", owner) if owner else q.is_("assigned_to", "null")
                moved_ids = {r["id"] for r in (q.in_("id", [r["id"] for r in chunk]).execute().data or [])}
                new = [r for r in chunk if r["id"] in moved_ids]
                if new:
                    _log_moves(db, tenant_id, new, receivers[target_id], owner, owner_names.get(owner) if owner else None,
                               method=method, reason=reason)
                    totals[target_id] = totals.get(target_id, 0) + len(new)
    finally:
        if on_moved and totals:
            on_moved(result())
    return result()


def move_leads_of_caller_on_leave(db, tenant_id: str, caller_id: str, now: datetime | None = None) -> dict:
    """Hand this person's open leads to the other active telecallers, round robin, and mark the leave handled.

    Nothing to move is still "handled": without the stamp start_due_leaves runs again every 5 minutes and
    bounces a lead an admin hands this person during the leave. Only no_one_free keeps retrying.
    """
    result = move_open_leads(db, tenant_id, str(caller_id), method="leave", reason=LEAVE_REASON, now=now)
    if not result["no_one_free"]:
        _mark_handled(db, tenant_id, str(caller_id))
    return result


def _mark_handled(db, tenant_id: str, caller_id: str) -> None:
    try:
        db.table("callers").update({"leave_leads_moved_at": datetime.now(timezone.utc).isoformat()}) \
            .eq("id", caller_id).eq("tenant_id", tenant_id).execute()
    except Exception as e:
        logger.warning("could not mark leave as handled for caller %s: %s", caller_id, e)


def _log_moves(db, tenant_id: str, leads: list[dict], target: dict, prev_id: str, prev_name: str | None, *,
               method: str = "leave", reason: str = LEAVE_REASON) -> None:
    """One Assignment Log row per lead (same shape as assignment.record_assignment_event). Never raises."""
    rows = [{
        "lead_id": lead["id"],
        "to_segment": lead.get("segment") if lead.get("segment") in ("A", "B", "C", "D") else "C",
        "event_type": "reassigned",
        "tenant_id": tenant_id,
        "metadata": {
            "caller_id": str(target["id"]),
            "caller_name": target.get("name"),
            "reason": reason,
            "method": method,
            "score": lead.get("score"),
            "matched_segments": [],
            "prev_caller_id": prev_id,
            "prev_caller_name": prev_name,
        },
    } for lead in leads]
    try:
        for start in range(0, len(rows), _CHUNK):
            db.table("lead_stage_events").insert(rows[start:start + _CHUNK]).execute()
    except Exception as e:
        logger.warning("assignment log write failed for %s move: %s", method, e)


def start_leave(db, tenant_id: str, caller_id: str, leave_from: date, leave_to: date, reason: str | None,
                now: datetime | None = None) -> dict:
    """Save the leave; when it starts today (or already has), move the open leads right away.

    A leave that starts later moves its leads on its first day (check_break_limits calls start_due_leaves).
    """
    db.table("callers").update({
        "leave_from": leave_from.isoformat(),
        "leave_to": leave_to.isoformat(),
        "leave_reason": (reason or "").strip() or None,
        "leave_leads_moved_at": None,
    }).eq("id", str(caller_id)).eq("tenant_id", tenant_id).execute()
    if leave_from <= today_ist(now):
        result = move_leads_of_caller_on_leave(db, tenant_id, str(caller_id), now)
        return {**result, "starts_later": False}
    return {"moved": 0, "to": [], "no_one_free": False, "capped": False, "starts_later": True}


def end_leave(db, tenant_id: str, caller_id: str) -> None:
    db.table("callers").update({
        "leave_from": None, "leave_to": None, "leave_reason": None, "leave_leads_moved_at": None,
    }).eq("id", str(caller_id)).eq("tenant_id", tenant_id).execute()


def start_due_leaves(db, now: datetime | None = None) -> int:
    """Move the leads of everyone whose leave has begun but was not handled yet. Returns how many people."""
    today = today_ist(now)
    try:
        rows = (
            db.table("callers").select("id,tenant_id,leave_from,leave_to")
            .eq("active", True).is_("leave_leads_moved_at", "null")
            .lte("leave_from", today.isoformat()).gte("leave_to", today.isoformat()).execute()
        ).data or []
    except Exception as e:
        logger.warning("start_due_leaves could not read callers: %s", e)
        return 0
    handled = 0
    for c in rows:
        try:
            move_leads_of_caller_on_leave(db, c["tenant_id"], c["id"], now)
            handled += 1
        except Exception as e:
            logger.warning("leave move failed for caller %s: %s", c.get("id"), e)
    return handled
