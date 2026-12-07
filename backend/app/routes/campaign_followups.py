"""Campaign follow-ups (Leads > Follow-ups and Settings > Follow-ups, Campaign Follow-up tab): named ladders
that follow one broadcast.

Same shape and rights as Lead Reply follow-ups (leads.view to read, leads.manage to change); the engine is
services/campaign_followups.py, the design docs/superpowers/specs/2026-12-01-campaign-followups-design.md.
Message hours (Settings > Account) apply here too; the daily limit is shared with Lead Reply and saved through its /settings route.
"""
import json
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query

from app.db.supabase import get_supabase
from app.dependencies.tenant import require_permission
from app.routes import lead_reply_followups as lead_reply
from app.routes.lead_reply_followups import FollowUpIn, _bad
from app.services import campaign_followups as engine
from app.services import followup_clock as fc
from app.services import lead_sources
from app.services import lead_reply_followups as svc

router = APIRouter()
require_leads_view = require_permission("leads.view")
require_leads_manage = require_permission("leads.manage")

PER_PAGE = 25
MAX_BROADCASTS = 100
_IST = timezone(timedelta(hours=5, minutes=30))
_ORIGIN = lead_reply.ORIGIN
_NO_BROADCAST = "Pick a broadcast"


class CampaignIn(FollowUpIn):
    broadcast_id: str
    clock: Literal["last_reply", "our_last", "both"] = "both"
    after_done: Literal["hand_back", "restart"] = "hand_back"


def _parse(value) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _label(b: dict) -> str:
    """"<template> · 27 Nov, 10:38 AM", then " · 34 people" once it has gone out, else " (scheduled)"."""
    name = b.get("template_name") or "Broadcast"
    fire = _parse(b.get("fire_at"))
    when = ""
    if fire:
        t = fire.astimezone(_IST)
        when = f" · {t.day} {t.strftime('%b')}, {t.hour % 12 or 12}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'}"
    if b.get("status") == "done":
        try:
            result = json.loads(b.get("result") or "{}")
            sent = int(result.get("sent") or 0)
        except (ValueError, TypeError, AttributeError):
            sent = 0
        return f"{name}{when} · {sent} people"
    return f"{name}{when} (scheduled)"


def _broadcasts(db, tenant_id: str, ids: list[str]) -> dict[str, dict]:
    if not ids:
        return {}
    rows = (db.table("scheduled_broadcasts").select("id, template_name, status, fire_at, result")
            .eq("tenant_id", tenant_id).in_("id", ids).execute().data or [])
    return {str(r["id"]): r for r in rows}


def _check_broadcast(db, tenant_id: str, broadcast_id: str) -> str:
    try:
        bid = str(UUID(str(broadcast_id)))
    except ValueError:
        _bad(_NO_BROADCAST)
    if bid not in _broadcasts(db, tenant_id, [bid]):
        _bad(_NO_BROADCAST)
    return bid


def _clean(db, tenant_id: str, body: CampaignIn) -> dict:
    """Same checks as a Lead Reply follow-up (and the same plain-words 400s), plus the broadcast and clock."""
    bid = _check_broadcast(db, tenant_id, body.broadcast_id)
    # No lead-source or form filter for a campaign: the broadcast already picks the people (2026-12-03).
    body = body.model_copy(update={"target_sources": [], "target_form_ids": []})
    row = lead_reply._clean(db, tenant_id, body, origin=_ORIGIN[body.clock])
    row.pop("target_sources", None)
    row.pop("target_form_ids", None)
    return {**row, "broadcast_id": bid, "clock": body.clock, "after_done": body.after_done}


def _sent_count(db, followup_id: str) -> int:
    res = (db.table(engine.TABLE).select("id", count="exact").eq("followup_id", followup_id)
           .in_("status", list(svc.SENT_STATUSES)).limit(1).execute())
    return int(res.count or 0)


def _out(db, row: dict, broadcast: dict | None = None) -> dict:
    keys = ("id", "name", "enabled", "target_segments", "target_group_id", "stop_on_booked", "stop_on_lost",
            "steps", "created_at", "broadcast_id", "clock", "after_done")
    if broadcast is None:
        broadcast = _broadcasts(db, row["tenant_id"], [str(row["broadcast_id"])]).get(str(row["broadcast_id"])) \
            if row.get("tenant_id") and row.get("broadcast_id") else None
    return {**{k: row.get(k) for k in keys},
            "broadcast_label": _label(broadcast) if broadcast else None,
            "sent_count": _sent_count(db, row["id"])}


def _own(db, tenant_id: str, followup_id: str) -> dict:
    try:
        fid = str(UUID(followup_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Follow-up not found")
    rows = (db.table("campaign_followups").select("*").eq("id", fid).eq("tenant_id", tenant_id)
            .limit(1).execute().data or [])
    if not rows:
        raise HTTPException(status_code=404, detail="Follow-up not found")
    return rows[0]


@router.get("")
def list_followups(ctx: dict = Depends(require_leads_view)):
    db = get_supabase()
    tenant_id = ctx["tenant_id"]
    rows = (db.table("campaign_followups").select("*").eq("tenant_id", tenant_id)
            .order("created_at", desc=True).execute().data or [])
    broadcasts = _broadcasts(db, tenant_id, list({str(r["broadcast_id"]) for r in rows if r.get("broadcast_id")}))
    return {"data": [_out(db, r, broadcasts.get(str(r.get("broadcast_id")), {})) for r in rows],
            "settings": svc.read_settings(tenant_id)}


@router.get("/broadcasts")
def list_broadcasts(ctx: dict = Depends(require_leads_view)):
    db = get_supabase()
    rows = (db.table("scheduled_broadcasts").select("id, template_name, status, fire_at, result")
            .eq("tenant_id", ctx["tenant_id"]).neq("status", "cancelled").neq("status", "failed")
            .order("fire_at", desc=True).limit(MAX_BROADCASTS).execute().data or [])
    return {"data": [{"id": r["id"], "label": _label(r)} for r in rows]}


@router.post("")
def create_followup(body: CampaignIn, ctx: dict = Depends(require_leads_manage)):
    db = get_supabase()
    tenant_id = ctx["tenant_id"]
    now = svc._iso(svc.utcnow())
    row = {**_clean(db, tenant_id, body), "tenant_id": tenant_id, "enabled_at": now, "created_at": now,
           "updated_at": now}
    created = db.table("campaign_followups").insert(row).execute().data or []
    return _out(db, created[0] if created else row)


@router.put("/{followup_id}")
def update_followup(followup_id: str, body: CampaignIn, ctx: dict = Depends(require_leads_manage)):
    db = get_supabase()
    tenant_id = ctx["tenant_id"]
    saved = _own(db, tenant_id, followup_id)
    now = svc._iso(svc.utcnow())
    row = {**_clean(db, tenant_id, body), "updated_at": now}
    switched_on = row["enabled"] and not saved.get("enabled")
    moved = row["enabled"] and (str(saved.get("broadcast_id")) != row["broadcast_id"] or saved.get("clock") != row["clock"])
    if switched_on or moved:
        row["enabled_at"] = now  # only rounds that start from now on
    if "enabled_at" in row or not row["enabled"]:
        # Steps waiting under the old settings will never go: show them as Skipped, not Waiting forever.
        fc.close_waiting(db, engine.TABLE, [saved["id"]], "changed", svc.utcnow())
    updated = (db.table("campaign_followups").update(row).eq("id", saved["id"]).eq("tenant_id", tenant_id)
               .execute().data or [])
    return _out(db, updated[0] if updated else {**saved, **row})


@router.delete("/{followup_id}")
def delete_followup(followup_id: str, ctx: dict = Depends(require_leads_manage)):
    db = get_supabase()
    saved = _own(db, ctx["tenant_id"], followup_id)
    db.table("campaign_followups").delete().eq("id", saved["id"]).eq("tenant_id", ctx["tenant_id"]).execute()
    return {"deleted": True}


@router.get("/{followup_id}/history")
def history(followup_id: str, page: int = Query(1, ge=1), ctx: dict = Depends(require_leads_view)):
    db = get_supabase()
    tenant_id = ctx["tenant_id"]
    saved = _own(db, tenant_id, followup_id)
    start = (page - 1) * PER_PAGE
    res = (db.table(engine.TABLE).select("*", count="exact").eq("tenant_id", tenant_id)
           .eq("followup_id", saved["id"]).order("created_at", desc=True).range(start, start + PER_PAGE - 1).execute())
    rows = res.data or []
    lead_ids = list({str(r["lead_id"]) for r in rows})
    leads = {}
    if lead_ids:
        for lead in (db.table("leads").select("id, name, phone, source, ad_campaign_id").eq("tenant_id", tenant_id)
                     .in_("id", lead_ids).execute().data or []):
            leads[str(lead["id"])] = lead
    mids = list({r["meta_message_id"] for r in rows if r.get("meta_message_id")})
    deliveries = {}
    if mids:
        for m in (db.table("messages")
                  .select("meta_message_id, delivery_status, delivery_error_code, delivery_error_title")
                  .eq("tenant_id", tenant_id).in_("meta_message_id", mids).execute().data or []):
            deliveries[m["meta_message_id"]] = m
    platforms = lead_sources.ad_platforms(db, [l.get("ad_campaign_id") for l in leads.values()])
    out = []
    for r in rows:
        lead = leads.get(str(r["lead_id"]), {})
        channel = lead_sources.SOURCE_LABELS.get(lead_sources.source_key(lead, platforms)) if lead else None
        status, why = lead_reply.shape_status(r, deliveries.get(r.get("meta_message_id")), channel)
        out.append({"id": r["id"], "lead_id": r["lead_id"], "lead_name": lead.get("name"),
                    "lead_phone": lead.get("phone"), "step_number": int(r.get("step_index") or 0) + 1,
                    "what": r.get("what"), "status": status, "why": why, "sent_at": r.get("created_at")})
    return {"data": out, "total": int(res.count or 0), "page": page, "per_page": PER_PAGE}
