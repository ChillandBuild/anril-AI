"""Businesses on one number: the Settings page API and the lead's business picker.
Read = any signed-in team member (the chat chip and badges need the names; About and the welcome
line only go to settings.view), edit = settings.manage; putting a lead on a business = leads.manage (as lead_tags).
A business is never hard-deleted: its private knowledge would turn Shared (FK ON DELETE SET NULL). DELETE archives."""
from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from app import config_dynamic
from app.db.supabase import get_supabase
from app.dependencies.tenant import _has_permission, get_tenant_and_role, require_permission
from app.services import business_lines as bl

router = APIRouter()
require_settings_manage = require_permission("settings.manage")
require_leads_manage = require_permission("leads.manage")

DEFAULT_WELCOME = "Welcome! What are you here for?"
_COLUMNS = ("id", "name", "blurb", "about", "position", "active")


def _trim(v):
    return v.strip() if isinstance(v, str) else v


def _same(a: str, b: str) -> bool:
    return a.strip().lower() == b.strip().lower()


class LineIn(BaseModel):
    name: str = Field(min_length=1, max_length=20)
    blurb: str = Field("", max_length=72)
    about: str = Field("", max_length=4000)
    _trim_name = field_validator("name", mode="before")(_trim)


class LinePatch(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=20)
    blurb: Optional[str] = Field(None, max_length=72)
    about: Optional[str] = Field(None, max_length=4000)
    position: Optional[int] = Field(None, ge=0, le=10000)
    active: Optional[bool] = None
    _trim_name = field_validator("name", mode="before")(_trim)


class SettingsIn(BaseModel):
    enabled: bool   # required: a PUT with only a welcome must not silently turn the feature off
    welcome: str = Field(DEFAULT_WELCOME, max_length=300)


class LeadLineIn(BaseModel):
    business_line_id: Optional[UUID] = None


def _out(row: dict) -> dict:
    return {k: row.get(k) for k in _COLUMNS}


def _all_lines(db, tenant_id: str) -> list[dict]:
    return (db.table("business_lines").select("*").eq("tenant_id", tenant_id)
            .order("position").order("name").execute().data or [])


def _find(db, tenant_id: str, line_id: str) -> dict:
    rows = (db.table("business_lines").select("*").eq("tenant_id", tenant_id)
            .eq("id", line_id).limit(1).execute().data)
    if not rows:
        raise HTTPException(status_code=404, detail="Business not found")
    return rows[0]


def _check_can_be_active(lines: list[dict], name: str, skip_id: Optional[str]) -> None:
    """The cap and the no-duplicate rule, over the other ACTIVE businesses."""
    others = [x for x in lines if x.get("active") and x["id"] != skip_id]
    if len(others) >= bl.MAX_LINES:
        raise HTTPException(status_code=422, detail=f"You can have at most {bl.MAX_LINES} businesses")
    if any(_same(x["name"], name) for x in others):
        raise HTTPException(status_code=422, detail="You already have a business with that name")


def _write(query):
    try:
        return query.execute().data
    except Exception as e:   # unique(tenant_id, name) is exact-case across archived rows too
        if "23505" in str(e) or "duplicate" in str(e).lower():
            raise HTTPException(status_code=422, detail="You already have a business with that name")
        raise


@router.get("/")
def get_business_lines(ctx: dict = Depends(get_tenant_and_role)):
    tid = ctx["tenant_id"]
    enabled = (config_dynamic.get_setting("business_lines_enabled", tenant_id=tid) or "").strip().lower() == "true"
    lines = [_out(x) for x in _all_lines(get_supabase(), tid)]
    if not _has_permission(ctx, "settings.view"):
        return {"enabled": enabled, "welcome": "", "lines": [{**x, "about": ""} for x in lines]}
    welcome = config_dynamic.get_setting("business_lines_welcome", tenant_id=tid) or DEFAULT_WELCOME
    return {"enabled": enabled, "welcome": welcome, "lines": lines}


@router.put("/settings")
def put_settings(body: SettingsIn, ctx: dict = Depends(require_settings_manage)):
    tid = ctx["tenant_id"]
    was_on = (config_dynamic.get_setting("business_lines_enabled", tenant_id=tid) or "").strip().lower() == "true"
    if body.enabled and not was_on:   # only leads that arrive after this moment get the picker
        config_dynamic.save_setting(bl.ENABLED_AT_KEY, datetime.now(timezone.utc).isoformat(), tenant_id=tid)
    config_dynamic.save_setting("business_lines_enabled", "true" if body.enabled else "false", tenant_id=tid)
    config_dynamic.save_setting("business_lines_welcome", body.welcome, tenant_id=tid)
    return {"enabled": body.enabled, "welcome": body.welcome}


@router.post("/")
def create_line(body: LineIn, ctx: dict = Depends(require_settings_manage)):
    db, tid = get_supabase(), ctx["tenant_id"]
    lines = _all_lines(db, tid)
    _check_can_be_active(lines, body.name, None)
    fields = {"name": body.name, "blurb": body.blurb, "about": body.about}
    # An archived business with this name still holds the name (unique per tenant): bring it back.
    archived = next((x for x in lines if not x.get("active") and _same(x["name"], body.name)), None)
    if archived:
        rows = _write(db.table("business_lines").update({**fields, "active": True})
                      .eq("tenant_id", tid).eq("id", archived["id"]))
    else:
        position = max([x.get("position") or 0 for x in lines], default=-1) + 1
        rows = _write(db.table("business_lines").insert(
            {"tenant_id": tid, **fields, "position": position, "active": True}))
    return _out(rows[0])


@router.patch("/leads/{lead_id}")
def patch_lead_line(lead_id: UUID, body: LeadLineIn, ctx: dict = Depends(require_leads_manage)):
    db, tid = get_supabase(), ctx["tenant_id"]
    lead_id = str(lead_id)
    line_id = str(body.business_line_id) if body.business_line_id else None
    if not (db.table("leads").select("id").eq("tenant_id", tid).eq("id", lead_id).limit(1).execute().data):
        raise HTTPException(status_code=404, detail="Lead not found")
    try:
        bl.set_lead_line(db, tid, lead_id, line_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"lead_id": lead_id, "business_line_id": line_id}


@router.patch("/{line_id}")
def patch_line(line_id: UUID, body: LinePatch, ctx: dict = Depends(require_settings_manage)):
    db, tid = get_supabase(), ctx["tenant_id"]
    line_id = str(line_id)
    current = _find(db, tid, line_id)
    changes = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    if not changes:
        return _out(current)
    lines = _all_lines(db, tid)
    name = changes.get("name", current["name"])
    if changes.get("active", current.get("active")):   # will be active: the cap and the name rule apply
        _check_can_be_active(lines, name, line_id)
    rows = _write(db.table("business_lines").update(changes).eq("tenant_id", tid).eq("id", line_id))
    return _out(rows[0])


@router.delete("/{line_id}")
def delete_line(line_id: UUID, ctx: dict = Depends(require_settings_manage)):
    db, tid = get_supabase(), ctx["tenant_id"]
    line_id = str(line_id)
    _find(db, tid, line_id)
    rows = _write(db.table("business_lines").update({"active": False}).eq("tenant_id", tid).eq("id", line_id))
    return _out(rows[0])
