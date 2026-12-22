"""Journeys: definitions (docs/plans/journeys-engine-step-1.md, section C; migration 408).

A journey is a start (TRIGGERS) and 1-5 steps. A step has the same keys as a Lead Reply follow-up step, so
lead_reply_followups.deliver_step sends it, plus `can_wait` (false = before an appointment: never held by
message hours or the daily limit) and `skip_if_sent` ({template_name, hours}: skip this step when that
template already reached the customer in the last N hours, e.g. the star request). Running them is
journey_runs.py.
"""
from datetime import datetime, timezone

from app.services.booking_setup import is_uuid
from app.services.template_params import template_status

TRIGGERS = {"booking_came": "A booking is marked Came",
            "booking_no_show": "A booking is marked Didn't come",
            # docs/plans/journeys-more-starts.md (migration 410); started from services/journey_starts.py
            "booking_paid": "A booking advance is paid",
            "order_paid": "An order is paid",
            "order_delivered": "An order is delivered",
            "order_date_moved": "An order's date is moved later",
            "item_asked": "Asks about an item",
            "cart_left": "Leaves items in the cart",
            "birthday": "It's their birthday",
            # docs/plans/offers.md D7 (migration 411); scanned in services/journey_starts.py
            "sale_ending_cart": "A sale ends soon and the item is in their cart",
            "sale_ending_asked": "A sale ends soon on an item they asked about",
            "coupon_unused": "A code ends soon and they haven't used it",
            # migration 417: the date saved on a booking they came for (services/next_visit.py)
            "next_visit_due": "Their next visit is tomorrow"}
BOOKING_TRIGGERS = frozenset({"booking_came", "booking_no_show", "booking_paid", "next_visit_due"})  # the only ones with a service
OFFER_TRIGGERS = frozenset({"sale_ending_cart", "sale_ending_asked", "coupon_unused"})  # the only ones with hours_before
HOURS_BEFORE_DEFAULT, MAX_HOURS_BEFORE = 24, 168
ORDER_STOP_DEFAULT = frozenset({"order_paid", "order_delivered", "item_asked", "cart_left"}) | OFFER_TRIGGERS
PRIORITIES = ("high", "normal", "low")         # who goes first when two are due the same day (journey_runs.py)
MESSAGE_TYPES = ("text", "template", "call")   # no AI steps yet: the AI writer only knows "you went quiet" nudges
MAX_NOTE = 200
MAX_STEPS = 5
MAX_WAIT_MINUTES = 400 * 24 * 60
MAX_NAME = 80
MAX_TEXT = 1000
MAX_SKIP_HOURS = 30 * 24


class JourneyError(ValueError):
    """Plain words for the owner (shown as a 400)."""


class JourneyNotFound(LookupError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _approved(db, tenant_id: str, name) -> bool:
    name = (name or "").strip() if isinstance(name, str) else ""
    return bool(name) and template_status(db, tenant_id, name) == "APPROVED"


def _clean_step(db, tenant_id: str, n: int, s: dict) -> dict:
    delay = s.get("delay_minutes")
    if not isinstance(delay, int) or isinstance(delay, bool) or not 0 <= delay <= MAX_WAIT_MINUTES:
        raise JourneyError(f"Step {n}: each wait must be from 0 minutes to 400 days")
    kind = s.get("message_type")
    if kind not in MESSAGE_TYPES:
        raise JourneyError(f"Step {n}: pick your text, a template or a call")
    row = {"delay_minutes": delay, "message_type": kind, "message_content": None, "template_name": None,
           "template_variables": None, "fallback_template_name": None, "fallback_template_variables": None,
           "can_wait": s.get("can_wait") is not False, "skip_if_sent": None}
    if kind == "call":                       # a task for a person, not a message: hours and the limit never hold it
        note = (s.get("note") or "").strip()
        if len(note) > MAX_NOTE:
            raise JourneyError(f"Step {n}: keep the call note under {MAX_NOTE} characters")
        row.update(note=note or None, can_wait=False)
    elif kind == "template":
        if not _approved(db, tenant_id, s.get("template_name")):
            raise JourneyError(f"Step {n}: pick an approved template")
        row["template_name"] = s["template_name"].strip()
        row["template_variables"] = list(s.get("template_variables") or [])
    else:                                    # text
        text = (s.get("message_content") or "").strip()
        if not text:
            raise JourneyError(f"Step {n} needs a message")
        if len(text) > MAX_TEXT:
            raise JourneyError(f"Step {n}: keep the message under {MAX_TEXT} characters")
        row["message_content"] = text
        # A journey starts from an event, not a message, so the 24-hour window is usually closed by now.
        if not (s.get("fallback_template_name") or "").strip():
            raise JourneyError(f"Step {n}: add a backup template for customers who haven't written in 24 hours")
        if not _approved(db, tenant_id, s["fallback_template_name"]):
            raise JourneyError(f"Step {n}: the backup must be an approved template")
        row["fallback_template_name"] = s["fallback_template_name"].strip()
        row["fallback_template_variables"] = list(s.get("fallback_template_variables") or [])
    skip = s.get("skip_if_sent")
    if skip:
        name = (skip.get("template_name") or "").strip()
        hours = skip.get("hours")
        if not name:
            raise JourneyError(f"Step {n}: pick the template that makes this step skip")
        if not isinstance(hours, int) or isinstance(hours, bool) or not 1 <= hours <= MAX_SKIP_HOURS:
            raise JourneyError(f"Step {n}: the skip window is from 1 to {MAX_SKIP_HOURS} hours")
        row["skip_if_sent"] = {"template_name": name, "hours": hours}
    return row


def validate(db, tenant_id: str, payload: dict) -> dict:
    """The journey as stored, or JourneyError in plain words."""
    name = (payload.get("name") or "").strip()
    if not name or len(name) > MAX_NAME:
        raise JourneyError(f"Give the journey a name of up to {MAX_NAME} characters")
    trigger = payload.get("trigger")
    if trigger not in TRIGGERS:
        raise JourneyError("Pick what makes the journey start")
    priority = payload.get("priority") or "normal"
    if priority not in PRIORITIES:
        raise JourneyError("Pick High, Normal or Low")
    service_ids = [str(x) for x in ((payload.get("trigger_filter") or {}).get("service_ids") or [])]
    if service_ids and trigger not in BOOKING_TRIGGERS:
        raise JourneyError("Services can only be picked for booking starts")
    if service_ids:
        own = set()
        if all(is_uuid(x) for x in service_ids):
            own = {str(r["id"]) for r in (db.table("booking_services").select("id").eq("tenant_id", tenant_id)
                                          .in_("id", service_ids).execute().data or [])}
        if set(service_ids) - own:
            raise JourneyError("Pick one of your own services")
    trigger_filter: dict = {"service_ids": list(dict.fromkeys(service_ids))} if service_ids else {}
    hours = (payload.get("trigger_filter") or {}).get("hours_before")
    if hours is not None and trigger not in OFFER_TRIGGERS:
        raise JourneyError("Hours before the end are only for offer starts")
    if trigger in OFFER_TRIGGERS:
        hours = HOURS_BEFORE_DEFAULT if hours is None else hours
        if isinstance(hours, bool) or not isinstance(hours, int) or not 1 <= hours <= MAX_HOURS_BEFORE:
            raise JourneyError(f"Pick 1 to {MAX_HOURS_BEFORE} hours before the end")
        trigger_filter["hours_before"] = hours
    steps = payload.get("steps") or []
    if not steps:
        raise JourneyError("Add at least one step")
    if len(steps) > MAX_STEPS:
        raise JourneyError(f"A journey can have up to {MAX_STEPS} steps")
    clean = [_clean_step(db, tenant_id, n, dict(s)) for n, s in enumerate(steps, start=1)]
    if trigger in OFFER_TRIGGERS:
        # Waits add up from the start; a step due at the end is stopped as "offer_ended" and never sends.
        due = 0
        for n, s in enumerate(clean, start=1):
            due += s["delay_minutes"]
            if due >= trigger_filter["hours_before"] * 60:
                raise JourneyError(f"Step {n}: it would go out after the offer ends (it starts "
                                   f"{trigger_filter['hours_before']} hours before). Shorten the waits")
    return {
        "name": name, "trigger": trigger,
        "trigger_filter": trigger_filter,
        "priority": priority,
        "steps": clean,
        "stop_on_reply": payload.get("stop_on_reply") is True,
        "stop_on_booked": payload.get("stop_on_booked") is not False,
        "stop_on_ordered": payload["stop_on_ordered"] is True if isinstance(payload.get("stop_on_ordered"), bool)
        else trigger in ORDER_STOP_DEFAULT,
        "enabled": payload.get("enabled") is True,
    }


def _name_taken(db, tenant_id: str, name: str, but: str | None = None) -> bool:
    rows = db.table("journeys").select("id").eq("tenant_id", tenant_id).eq("name", name).execute().data or []
    return any(str(r["id"]) != str(but) for r in rows)


def get_journey(db, tenant_id: str, journey_id: str) -> dict:
    rows = (db.table("journeys").select("*").eq("tenant_id", tenant_id).eq("id", str(journey_id))
            .limit(1).execute().data or [])
    if not rows:
        raise JourneyNotFound(journey_id)
    return rows[0]


def list_journeys(db, tenant_id: str) -> list[dict]:
    """This business's journeys, each with how many customers are in it now (test runs left out)."""
    rows = (db.table("journeys").select("*").eq("tenant_id", tenant_id).order("created_at")
            .execute().data or [])
    if not rows:
        return []
    running = (db.table("journey_runs").select("journey_id").eq("tenant_id", tenant_id)
               .eq("status", "running").is_("test_phone", "null")
               .in_("journey_id", [str(r["id"]) for r in rows]).execute().data or [])
    counts: dict[str, int] = {}
    for r in running:
        counts[str(r["journey_id"])] = counts.get(str(r["journey_id"]), 0) + 1
    return [{**r, "in_it_now": counts.get(str(r["id"]), 0)} for r in rows]


def create_journey(db, tenant_id: str, payload: dict, user_id: str | None) -> dict:
    row = validate(db, tenant_id, payload)
    if _name_taken(db, tenant_id, row["name"]):
        raise JourneyError("You already have a journey with this name")
    now = _now()
    return (db.table("journeys").insert({**row, "tenant_id": tenant_id, "version": 1, "created_by": user_id,
                                         "created_at": now, "updated_at": now}).execute().data or [{}])[0]


def update_journey(db, tenant_id: str, journey_id: str, payload: dict) -> dict:
    """Edit it. The version goes up only when the steps change; running customers keep their own copy. The
    priority isn't part of that copy: a new one counts for everyone in it from the next message."""
    old = get_journey(db, tenant_id, journey_id)
    row = validate(db, tenant_id, {**payload, "priority": payload.get("priority") or old.get("priority")})
    if _name_taken(db, tenant_id, row["name"], but=old["id"]):
        raise JourneyError("You already have a journey with this name")
    version = int(old.get("version") or 1) + (1 if row["steps"] != old.get("steps") else 0)
    patch = {**row, "version": version, "updated_at": _now()}
    db.table("journeys").update(patch).eq("tenant_id", tenant_id).eq("id", str(old["id"])).execute()
    return {**old, **patch}


def set_enabled(db, tenant_id: str, journey_id: str, on: bool) -> dict:
    """The on/off switch. Turning off never validates, so it always works (a template may have lost its
    approval since the save); turning on checks the stored journey first. The version doesn't change."""
    old = get_journey(db, tenant_id, journey_id)
    if on:
        validate(db, tenant_id, {**old, "enabled": True})
    patch = {"enabled": bool(on), "updated_at": _now()}
    db.table("journeys").update(patch).eq("tenant_id", tenant_id).eq("id", str(old["id"])).execute()
    return {**old, **patch}


_STEP_COUNTS = ("sent", "sent_fallback", "failed", "skipped")


def _step_row(index, what: str) -> dict:
    return {"index": index, "what": what, **{k: 0 for k in _STEP_COUNTS}}


def report(db, tenant_id: str, journey_id: str) -> dict:
    """One journey's results from grouped counts (migration 409; test runs left out). Steps are the journey's
    current ones; counts for steps an older, longer version had go in a last "Earlier versions" row. Waiting
    rows are rewritten when the step goes, so "held" is who is held right now."""
    from app.services.journey_runs import words
    j = get_journey(db, tenant_id, journey_id)
    rows = db.rpc("journey_report_counts", {"p_tenant_id": tenant_id, "p_journey_id": str(j["id"])}).execute().data or []
    current = j.get("steps") or []
    steps = [_step_row(i, "Your text" if s.get("message_type") == "text" else (s.get("template_name") or "Template"))
             for i, s in enumerate(current)]
    earlier = _step_row(None, "Earlier versions")
    runs = {"running": 0, "finished": 0, "stopped": 0}
    held, stopped = [], []
    for r in rows:
        kind, key, n = r.get("kind"), r.get("key"), int(r.get("n") or 0)
        if kind == "run_status" and key in runs:
            runs[key] += n
        elif kind == "stop_reason":
            stopped.append({"code": key, "words": words(key), "n": n})
        elif kind == "waiting_reason":
            held.append({"code": key, "words": words(key), "n": n})
        elif kind == "step_status" and key in _STEP_COUNTS:
            i = r.get("step_index")
            target = steps[i] if isinstance(i, int) and 0 <= i < len(steps) else earlier
            target[key] += n
    if any(earlier[k] for k in _STEP_COUNTS):
        steps.append(earlier)
    return {"started": sum(runs.values()), **runs, "steps": steps,
            "held_now": sorted(held, key=lambda x: -x["n"]), "stopped_why": sorted(stopped, key=lambda x: -x["n"])}


def delete_journey(db, tenant_id: str, journey_id: str) -> None:
    """Delete it; its runs and history go with it (ON DELETE CASCADE)."""
    old = get_journey(db, tenant_id, journey_id)
    db.table("journeys").delete().eq("tenant_id", tenant_id).eq("id", str(old["id"])).execute()
