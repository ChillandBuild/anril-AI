"""Lead Reply follow-ups (Leads > Follow-ups and Settings > Follow-ups, first tab).

Each follow-up: a name, who gets it, and 1-5 steps. The engine is services/lead_reply_followups.py;
the design is docs/superpowers/specs/2026-11-30-lead-reply-followups-design.md. Same rights as the
other follow-ups: leads.view to read, leads.manage to change.
"""
import re
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from app.config_dynamic import save_setting
from app.db.supabase import get_supabase
from app.dependencies.tenant import require_permission
from app.services import lead_reply_followups as svc
from app.services import followup_clock as fc
from app.services import lead_sources
from app.services.send_reasons import explain
from app.services.template_params import template_status

router = APIRouter()
require_leads_view = require_permission("leads.view")
require_leads_manage = require_permission("leads.manage")

PER_PAGE = 25
MAX_NAME = 80
MAX_TEXT = 1000
_TIME = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


class StepIn(BaseModel):
    delay_minutes: int
    message_type: str
    message_content: str | None = None
    template_name: str | None = None
    template_variables: list[str] | None = None
    fallback_template_name: str | None = None
    fallback_template_variables: list[str] | None = None


class FollowUpIn(BaseModel):
    name: str
    enabled: bool = True
    target_segments: list[str]
    target_sources: list[str] = []
    target_group_id: str | None = None
    target_form_ids: list[str] = []
    clock: Literal["last_reply", "our_last", "both"] = "both"
    stop_on_booked: bool = True
    stop_on_lost: bool = True
    steps: list[StepIn]


class SettingsIn(BaseModel):
    quiet_enabled: bool
    quiet_start: str
    quiet_end: str
    daily_cap: int


def _bad(detail: str):
    raise HTTPException(status_code=400, detail=detail)


def _approved(db, tenant_id: str, name: str | None) -> bool:
    return bool((name or "").strip()) and template_status(db, tenant_id, name.strip()) == "APPROVED"


# What the 24-hour rule counts from, by clock (named in the "needs an approved template" message).
ORIGIN = {"last_reply": "their last reply", "our_last": "our last message",
          "both": "their last message or ours (whichever came last)"}


def clean_steps(db, tenant_id: str, steps: list[StepIn], origin: str = "the lead's last message") -> list[dict]:
    """The steps as stored, or a 400 in plain words. `origin` names what the 24-hour clock counts from."""
    if not steps:
        _bad("Add at least one step")
    if len(steps) > svc.MAX_STEPS:
        _bad(f"A follow-up can have up to {svc.MAX_STEPS} steps")
    out, total = [], 0
    for n, s in enumerate(steps, start=1):
        if not 1 <= s.delay_minutes <= svc.MAX_DELAY_MINUTES:
            _bad(f"Step {n}: each wait must be from 1 minute to 30 days")
        if s.message_type not in svc.MESSAGE_TYPES:
            _bad(f"Step {n}: pick AI, your text or a template")
        total += s.delay_minutes
        if total >= svc.WINDOW_MINUTES and s.message_type != "template":
            _bad(f"Step {n} goes 24 hours or more after {origin}, so it needs an approved template")
        row = {"delay_minutes": s.delay_minutes, "message_type": s.message_type, "message_content": None,
               "template_name": None, "template_variables": None,
               "fallback_template_name": None, "fallback_template_variables": None}
        if s.message_type == "template":
            if not _approved(db, tenant_id, s.template_name):
                _bad(f"Step {n}: pick an approved template")
            row["template_name"] = s.template_name.strip()
            row["template_variables"] = s.template_variables or []
        else:
            if s.message_type == "text":
                text = (s.message_content or "").strip()
                if not text:
                    _bad(f"Step {n} needs a message")
                if len(text) > MAX_TEXT:
                    _bad(f"Step {n}: keep the message under {MAX_TEXT} characters")
                row["message_content"] = text
            if (s.fallback_template_name or "").strip():
                if not _approved(db, tenant_id, s.fallback_template_name):
                    _bad(f"Step {n}: the backup must be an approved template")
                row["fallback_template_name"] = s.fallback_template_name.strip()
                row["fallback_template_variables"] = s.fallback_template_variables or []
        out.append(row)
    return out


def _check_forms(db, tenant_id: str, body: FollowUpIn) -> list[str]:
    """Form ids as stored: only this business's own forms, and only when Instant forms is a ticked source."""
    wanted = list(dict.fromkeys(str(f) for f in body.target_form_ids))
    if not wanted or "instant_forms" not in body.target_sources:
        return []
    own = {str(r["form_id"]) for r in (db.table("meta_lead_forms").select("form_id").eq("tenant_id", tenant_id)
                                       .in_("form_id", wanted).execute().data or [])}
    if set(wanted) - own:
        _bad("Pick one of your own forms")
    return wanted


def _clean(db, tenant_id: str, body: FollowUpIn, origin: str = "the lead's last message") -> dict:
    from app.routes.reengagement import _check_group

    name = body.name.strip()
    if not name:
        _bad("Give the follow-up a name")
    if len(name) > MAX_NAME:
        _bad(f"Keep the name under {MAX_NAME} characters")
    segments = [s for s in svc.SEGMENTS if s in set(body.target_segments)]
    if not segments or set(body.target_segments) - set(svc.SEGMENTS):
        _bad("Pick at least one lead type")
    if set(body.target_sources) - set(lead_sources.SOURCE_KEYS):
        _bad("Unknown lead source")
    return {
        "name": name,
        "enabled": body.enabled,
        "target_segments": segments,
        "target_sources": [k for k in lead_sources.SOURCE_KEYS if k in set(body.target_sources)],
        "target_group_id": _check_group(db, tenant_id, body.target_group_id),
        "target_form_ids": _check_forms(db, tenant_id, body),
        "clock": body.clock,
        "stop_on_booked": body.stop_on_booked,
        "stop_on_lost": body.stop_on_lost,
        "steps": clean_steps(db, tenant_id, body.steps, origin=origin),
    }


def _sent_count(db, followup_id: str) -> int:
    res = (db.table("lead_reply_followup_sends").select("id", count="exact").eq("followup_id", followup_id)
           .in_("status", list(svc.SENT_STATUSES)).limit(1).execute())
    return int(res.count or 0)


def _out(db, row: dict) -> dict:
    keys = ("id", "name", "enabled", "target_segments", "target_sources", "target_group_id",
            "target_form_ids", "clock", "stop_on_booked", "stop_on_lost", "steps", "created_at")
    out = {k: row.get(k) for k in keys}
    out["target_form_ids"] = out["target_form_ids"] or []
    return {**out, "sent_count": _sent_count(db, row["id"])}


def _own(db, tenant_id: str, followup_id: str) -> dict:
    try:
        fid = str(UUID(followup_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Follow-up not found")
    rows = (db.table("lead_reply_followups").select("*").eq("id", fid).eq("tenant_id", tenant_id)
            .limit(1).execute().data or [])
    if not rows:
        raise HTTPException(status_code=404, detail="Follow-up not found")
    return rows[0]


@router.get("")
def list_followups(ctx: dict = Depends(require_leads_view)):
    db = get_supabase()
    rows = (db.table("lead_reply_followups").select("*").eq("tenant_id", ctx["tenant_id"])
            .order("created_at", desc=True).execute().data or [])
    return {"data": [_out(db, r) for r in rows], "settings": svc.read_settings(ctx["tenant_id"])}


@router.get("/forms")
def list_forms(ctx: dict = Depends(require_leads_view)):
    db = get_supabase()
    rows = (db.table("meta_lead_forms").select("form_id, name, status, meta_created_at")
            .eq("tenant_id", ctx["tenant_id"]).order("meta_created_at", desc=True).execute().data or [])
    return {"data": [{"form_id": r["form_id"], "name": r.get("name"), "status": r.get("status")} for r in rows]}


@router.put("/settings")
def save_settings(body: SettingsIn, ctx: dict = Depends(require_leads_manage)):
    if not (_TIME.match(body.quiet_start) and _TIME.match(body.quiet_end)):
        _bad("Quiet hours need a start and end time")
    if not 1 <= body.daily_cap <= svc.MAX_CAP:
        _bad(f"The daily limit is from 1 to {svc.MAX_CAP}")
    tenant_id = ctx["tenant_id"]
    save_setting(svc.QUIET_ENABLED_KEY, "true" if body.quiet_enabled else "false", tenant_id=tenant_id)
    save_setting(svc.QUIET_START_KEY, body.quiet_start, tenant_id=tenant_id)
    save_setting(svc.QUIET_END_KEY, body.quiet_end, tenant_id=tenant_id)
    save_setting(svc.DAILY_CAP_KEY, str(body.daily_cap), tenant_id=tenant_id)
    return svc.read_settings(tenant_id)


@router.post("")
def create_followup(body: FollowUpIn, ctx: dict = Depends(require_leads_manage)):
    db = get_supabase()
    tenant_id = ctx["tenant_id"]
    now = svc._iso(svc.utcnow())
    row = {**_clean(db, tenant_id, body, origin=ORIGIN[body.clock]), "tenant_id": tenant_id, "enabled_at": now,
           "created_at": now, "updated_at": now}
    created = db.table("lead_reply_followups").insert(row).execute().data or []
    return _out(db, created[0] if created else row)


@router.put("/{followup_id}")
def update_followup(followup_id: str, body: FollowUpIn, ctx: dict = Depends(require_leads_manage)):
    db = get_supabase()
    tenant_id = ctx["tenant_id"]
    saved = _own(db, tenant_id, followup_id)
    now = svc._iso(svc.utcnow())
    row = {**_clean(db, tenant_id, body, origin=ORIGIN[body.clock]), "updated_at": now}
    switched_on = row["enabled"] and not saved.get("enabled")
    if switched_on or (row["enabled"] and saved.get("clock") != row["clock"]):
        row["enabled_at"] = now  # switched back on or clock changed: only conversations from now on
    if "enabled_at" in row or not row["enabled"]:
        # Steps waiting under the old settings will never go: show them as Skipped, not Waiting forever.
        fc.close_waiting(db, svc.TABLE, [saved["id"]], "changed", svc.utcnow())
    updated = (db.table("lead_reply_followups").update(row).eq("id", saved["id"]).eq("tenant_id", tenant_id)
               .execute().data or [])
    return _out(db, updated[0] if updated else {**saved, **row})


@router.delete("/{followup_id}")
def delete_followup(followup_id: str, ctx: dict = Depends(require_leads_manage)):
    db = get_supabase()
    saved = _own(db, ctx["tenant_id"], followup_id)
    db.table("lead_reply_followups").delete().eq("id", saved["id"]).eq("tenant_id", ctx["tenant_id"]).execute()
    return {"deleted": True}


def shape_status(r: dict, delivery: dict | None, channel: str | None = None) -> tuple[str, str | None]:
    """(status, why) for one History row. Rows with a reason_code use its plain words; older ones fall back to
    send_reasons on our own reason or on Meta's delivery error."""
    status = r.get("status")
    if status in ("waiting", "skipped"):
        code = r.get("reason_code") or ""
        if status == "skipped" and r.get("reason"):
            return status, r["reason"]   # written with its details, e.g. which follow-up has the lead
        return status, fc.reason_words(code, channel=channel) or None
    if status == "skipped_window":
        return "skipped", fc.reason_words("skipped_window")
    if status == "failed":
        return "not_sent", explain(r.get("reason"))["text"]
    if status == "sent_fallback" and not delivery:
        return "sent_fallback", None
    ds = ((delivery or {}).get("delivery_status") or "sent").lower()
    if ds in ("read", "delivered"):
        return ds, None
    if ds == "failed":
        info = explain((delivery or {}).get("delivery_error_title"), code=(delivery or {}).get("delivery_error_code"))
        return "not_sent", info["text"]
    return ("sent_fallback" if status == "sent_fallback" else "sent"), None


@router.get("/{followup_id}/history")
def history(followup_id: str, page: int = Query(1, ge=1), ctx: dict = Depends(require_leads_view)):
    db = get_supabase()
    tenant_id = ctx["tenant_id"]
    saved = _own(db, tenant_id, followup_id)
    start = (page - 1) * PER_PAGE
    res = (db.table("lead_reply_followup_sends").select("*", count="exact")
           .eq("tenant_id", tenant_id).eq("followup_id", saved["id"])
           .order("created_at", desc=True).range(start, start + PER_PAGE - 1).execute())
    rows = res.data or []
    lead_ids = list({str(r["lead_id"]) for r in rows})
    leads = {}
    if lead_ids:
        for lead in (db.table("leads").select("id, name, phone, segment, source, ad_campaign_id")
                     .eq("tenant_id", tenant_id).in_("id", lead_ids).execute().data or []):
            leads[str(lead["id"])] = lead
    platforms = lead_sources.ad_platforms(db, [l.get("ad_campaign_id") for l in leads.values()])
    out = []
    for r in rows:
        lead = leads.get(str(r["lead_id"]), {})
        key = lead_sources.source_key(lead, platforms) if lead else "other"
        label = lead_sources.SOURCE_LABELS.get(key, "Other")
        status, why = shape_status(r, None, channel=label)
        out.append({
            "id": r["id"], "lead_id": r["lead_id"], "lead_name": lead.get("name"), "lead_phone": lead.get("phone"),
            "lead_segment": lead.get("segment"), "source_label": label,
            "step_number": int(r.get("step_index") or 0) + 1, "what": r.get("what"), "status": status,
            "why": why, "reason": r.get("reason"), "sent_at": r.get("created_at"),
        })
    return {"data": out, "total": int(res.count or 0), "page": page, "per_page": PER_PAGE}
