"""Bulk Calls, live connect: which telecaller's mobile rings when someone presses 1.

A campaign with on_interested = 'connect' keeps the call up after the key press and joins it to ONE
free telecaller (services/voice_campaign_results._start_connect asks this module who).

"Free" means all of: active (not on break, not logged out), inside their shift, not on leave, not the
owner, has a valid Indian mobile saved, not on a dashboard call, and not already being rung or talking
on another bulk call.

Example (AstroTamil, 7:00 pm): Lakshmi is active and idle, Priya is on break, Arun is mid-call.
  pick_free_telecaller(...) -> {"id": "<Lakshmi's caller id>", "name": "Lakshmi", "phone": "919840011223", "user_id": "<her login>"}
  One minute later Lakshmi is talking to Ravi from a bulk call -> None (the person gets a call-back instead).
"""
from __future__ import annotations

from collections.abc import Collection
from datetime import datetime

from app.services import assignment
from app.services.voice_campaign_common import CALLS, CONNECT_LIVE, DIALING, normalize_phone


def _pool_with_mobiles(db, tenant_id: str) -> list[dict]:
    """The assignment pool, each row given a normalized 'phone'; rows with no valid mobile are dropped.
    Example: Lakshmi saved '+91 98400 11223' -> phone '919840011223'; Arun saved '044 2345 6789' -> dropped."""
    pool = assignment.eligible_callers(db, tenant_id)
    if not pool:
        return []
    rows = (db.table("callers").select("id,phone").eq("tenant_id", tenant_id)
            .in_("id", [c["id"] for c in pool]).execute().data or [])
    phones = {r["id"]: normalize_phone(r.get("phone") or "") for r in rows}
    return [{**c, "phone": phones[c["id"]]} for c in pool if phones.get(c["id"])]


def _busy_on_bulk_calls(db, tenant_id: str) -> set[str]:
    """Telecallers being rung or talking on a bulk call right now."""
    rows = (db.table(CALLS).select("connect_caller_id").eq("tenant_id", tenant_id)
            .eq("status", DIALING).in_("connect_status", list(CONNECT_LIVE)).execute().data or [])
    return {r["connect_caller_id"] for r in rows if r.get("connect_caller_id")}


def _free_telecallers(db, tenant_id: str, now: datetime | None) -> tuple[list[dict], list[dict]]:
    """(telecallers with a valid mobile, the free ones among them), both in pool order.
    The dashboard-call check costs one query per person, so it runs last, on the people who passed the rest."""
    with_mobile = _pool_with_mobiles(db, tenant_id)
    if not with_mobile:
        return [], []
    cfg = assignment.get_telecalling_config(tenant_id, db)
    hour = assignment.ist_hour(now)
    busy = _busy_on_bulk_calls(db, tenant_id)
    ready = [c for c in with_mobile
             if c.get("status") == "active" and assignment.caller_in_shift(c, cfg, hour) and c["id"] not in busy]
    free = [c for c in ready if not assignment.is_caller_on_call(db, c["id"], tenant_id)]
    return with_mobile, free


def pick_free_telecaller(db, tenant_id: str, *, prefer_caller_id: str | None = None,
                         exclude: Collection[str] = (), now: datetime | None = None) -> dict | None:
    """The telecaller to ring, as {"id", "name", "phone", "user_id"} with phone like '919840011223', or None.
    prefer_caller_id (the lead's current owner) wins when that telecaller is free.
    user_id is the telecaller's login: the bell alert "you've been assigned Ravi" goes to it.
    exclude = telecallers to skip: another call took them in the instant between our look and our claim."""
    _, free = _free_telecallers(db, tenant_id, now)
    free = [c for c in free if c["id"] not in exclude]
    if not free:
        return None
    chosen = next((c for c in free if c["id"] == prefer_caller_id), None)
    if chosen is None:  # fewest open leads; min() keeps the first of a tie, which is pool order
        chosen = min(free, key=lambda c: assignment._open_lead_count(db, tenant_id, c["id"]))
    return {"id": chosen["id"], "name": chosen.get("name") or "", "phone": chosen["phone"],
            "user_id": chosen.get("user_id")}


def count_ready_telecallers(db, tenant_id: str, now: datetime | None = None) -> dict:
    """For the confirm step's hint line: {"with_mobile": 3, "free_now": 2, "free_names": ["Lakshmi", "Priya"]}.
    with_mobile = telecallers in the pool with a valid mobile saved (free or not)."""
    with_mobile, free = _free_telecallers(db, tenant_id, now)
    return {"with_mobile": len(with_mobile), "free_now": len(free),
            "free_names": [c.get("name") or "" for c in free[:3]]}
