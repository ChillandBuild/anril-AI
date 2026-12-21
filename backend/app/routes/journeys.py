"""Journeys API (docs/plans/journeys-engine-step-1.md, section F; migration 408).

journeys.view to read, journeys.manage to change. The business always comes from the signed-in session
(ctx["tenant_id"]), never from the request body; another business's journey or run is a 404.
"""
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.db.supabase import get_supabase
from app.dependencies.tenant import require_permission
from app.routes.auto_messages import _SlidingWindow
from app.services import daily_limit
from app.services.call_rules import ist_day_start_utc
from app.services import journey_runs as runs_svc
from app.services import journeys as svc
from app.services.audit_log import record_audit_event

router = APIRouter()
require_view = require_permission("journeys.view")
require_manage = require_permission("journeys.manage")

# Test sends go to a real phone and cost a message (same limits as the Auto-Messages preview).
_test_limiter = _SlidingWindow(5, 60)
TEST_AUDIT_ACTION = "journeys.test_sent"
TEST_DAILY_LIMIT = 20
RUNS_SHOWN = 100


class JourneyIn(BaseModel):
    name: str
    trigger: str
    trigger_filter: dict = {}
    steps: list[dict]
    stop_on_reply: bool = False
    stop_on_booked: bool = True
    stop_on_ordered: bool | None = None   # None: the start's default (svc.ORDER_STOP_DEFAULT)
    priority: str | None = None           # None: Normal, or what it already is
    enabled: bool = False


class TestIn(BaseModel):
    phone: str


class SettingsIn(BaseModel):
    daily_cap: int


class EnabledIn(BaseModel):
    on: bool


def _call(fn, *args):
    try:
        return fn(*args)
    except svc.JourneyError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except svc.JourneyNotFound:
        raise HTTPException(status_code=404, detail="Journey not found")


@router.get("")
def list_journeys(ctx: dict = Depends(require_view)):
    return {"data": svc.list_journeys(get_supabase(), ctx["tenant_id"])}


@router.get("/triggers")
def list_triggers(ctx: dict = Depends(require_view)):
    return {"data": [{"key": k, "label": v} for k, v in svc.TRIGGERS.items()]}


@router.get("/services")
def list_services(ctx: dict = Depends(require_view)):
    """Names for the "only for some services" picker. Read-only, so it needs no bookings access
    (Bookings' own /setup creates a settings row on first open)."""
    rows = (get_supabase().table("booking_services").select("id, name, active").eq("tenant_id", ctx["tenant_id"])
            .order("sort").execute().data or [])
    return {"data": rows}


@router.get("/settings")
def read_settings(ctx: dict = Depends(require_view)):
    return {"daily_cap": daily_limit.cap(ctx["tenant_id"]), "max_cap": daily_limit.MAX_CAP}


@router.put("/settings")
def save_settings(body: SettingsIn, ctx: dict = Depends(require_manage)):
    try:
        value = daily_limit.set_cap(ctx["tenant_id"], body.daily_cap)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"daily_cap": value, "max_cap": daily_limit.MAX_CAP}


@router.get("/for-lead/{lead_id}")
def journeys_for_lead(lead_id: UUID, ctx: dict = Depends(require_view)):
    """One customer's journeys, for the card in the chat panel."""
    return {"data": runs_svc.for_lead(get_supabase(), ctx["tenant_id"], str(lead_id))}


@router.post("")
def create_journey(body: JourneyIn, ctx: dict = Depends(require_manage)):
    return _call(svc.create_journey, get_supabase(), ctx["tenant_id"], body.model_dump(), ctx.get("user_id"))


@router.patch("/{journey_id}")
def update_journey(journey_id: UUID, body: JourneyIn, ctx: dict = Depends(require_manage)):
    return _call(svc.update_journey, get_supabase(), ctx["tenant_id"], str(journey_id), body.model_dump())


@router.post("/{journey_id}/enabled")
def set_enabled(journey_id: UUID, body: EnabledIn, ctx: dict = Depends(require_manage)):
    """On/off. Off always works; on checks the journey first."""
    return _call(svc.set_enabled, get_supabase(), ctx["tenant_id"], str(journey_id), body.on)


@router.get("/{journey_id}/report")
def journey_report(journey_id: UUID, ctx: dict = Depends(require_view)):
    return _call(svc.report, get_supabase(), ctx["tenant_id"], str(journey_id))


@router.delete("/{journey_id}")
def delete_journey(journey_id: UUID, ctx: dict = Depends(require_manage)):
    _call(svc.delete_journey, get_supabase(), ctx["tenant_id"], str(journey_id))
    return {"ok": True}


@router.get("/{journey_id}/runs")
def list_runs(journey_id: UUID, ctx: dict = Depends(require_view)):
    """Who is in this journey (newest first), where they are, and each step's history."""
    db, tenant_id = get_supabase(), ctx["tenant_id"]
    j = _call(svc.get_journey, db, tenant_id, str(journey_id))
    rows = (db.table("journey_runs").select("id, lead_id, test_phone, status, stop_reason, next_index, next_at, hold_until, journey_version, started_at, created_at").eq("tenant_id", tenant_id).eq("journey_id", str(j["id"]))
            .order("created_at", desc=True).limit(RUNS_SHOWN).execute().data or [])
    lead_ids = list({str(r["lead_id"]) for r in rows if r.get("lead_id")})
    names = {str(l["id"]): l.get("name") or l.get("phone") for l in (
        db.table("leads").select("id, name, phone").eq("tenant_id", tenant_id).in_("id", lead_ids)
        .execute().data or [])} if lead_ids else {}
    history: dict[str, list[dict]] = {}
    if rows:
        for s in (db.table("journey_sends").select("run_id, step_index, status, reason_code, reason, what, created_at")
                  .eq("tenant_id", tenant_id).in_("run_id", [str(r["id"]) for r in rows]).execute().data or []):
            history.setdefault(str(s["run_id"]), []).append(s)
    return {"data": [{
        "id": r["id"], "lead_id": r.get("lead_id"), "lead_name": names.get(str(r.get("lead_id"))),
        "test": bool(r.get("test_phone")), "status": r["status"], "stop_reason": r.get("stop_reason"),
        "stop_words": runs_svc.words(r["stop_reason"]) if r.get("stop_reason") else None,
        "next_index": r.get("next_index"), "next_at": r.get("next_at"), "hold_until": r.get("hold_until"),
        "journey_version": r.get("journey_version"), "started_at": r.get("started_at"),
        "history": sorted(history.get(str(r["id"]), []), key=lambda s: s["step_index"]),
    } for r in rows]}


def _tests_sent_today(db, tenant_id: str) -> int:
    return (db.table("app_audit_logs").select("id", count="exact").eq("tenant_id", tenant_id)
            .eq("action", TEST_AUDIT_ACTION)
            .gte("created_at", ist_day_start_utc(datetime.now(timezone.utc)).isoformat())
            .limit(1).execute()).count or 0


@router.post("/{journey_id}/test")
def test_journey(journey_id: UUID, body: TestIn, ctx: dict = Depends(require_manage)):
    """Runs the journey for the number typed in, every wait 1 minute. Any valid mobile number is accepted
    (nothing proves it is the owner's), so every attempt is audited with the last 4 digits only, and a
    business gets 20 a day."""
    from app.routes.upload import _normalize_phone
    db, tenant_id = get_supabase(), ctx["tenant_id"]
    phone = _normalize_phone(body.phone)
    if not phone:
        return JSONResponse(status_code=422, content={"detail": "Enter a valid mobile number", "code": "invalid_phone"})
    j = _call(svc.get_journey, db, tenant_id, str(journey_id))
    if not _test_limiter.allow(tenant_id):
        return JSONResponse(status_code=429, content={"detail": "Too many tests. Try again in a minute.",
                                                      "code": "rate_limited"})
    if _tests_sent_today(db, tenant_id) >= TEST_DAILY_LIMIT:
        return JSONResponse(status_code=429, content={
            "detail": f"You've run {TEST_DAILY_LIMIT} tests today. Try again tomorrow.", "code": "test_daily_limit"})
    run = runs_svc.start_test(db, tenant_id, str(j["id"]), phone)
    record_audit_event(
        db, tenant_id=tenant_id, actor_user_id=ctx.get("user_id"), actor_role=ctx.get("role"),
        action=TEST_AUDIT_ACTION, target_type="journey", target_id=str(j["id"]),
        metadata={"journey_id": str(j["id"]), "phone_last4": phone[-4:]},
    )
    return {"run_id": run.get("id"), "status": "started"}


@router.post("/runs/{run_id}/stop")
def stop_run(run_id: UUID, ctx: dict = Depends(require_manage)):
    if not runs_svc.stop_run(get_supabase(), ctx["tenant_id"], str(run_id)):
        raise HTTPException(status_code=404, detail="This customer isn't in a running journey")
    return {"ok": True}
