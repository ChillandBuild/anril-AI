"""Call Review — the admin page for reviewing a telecaller's calls, scores and notes."""
import re
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query

from app.db.supabase import get_supabase
from app.dependencies.tenant import require_permission
from app.routes.calls import CALL_CARD_FIELDS
from app.services.assignment import get_telecalling_config
from app.services.audit_log import record_audit_event
from app.services.call_evaluation import strip_evaluation
from app.services.call_rules import mask_phone
from app.services.call_review import summarize_leads
from app.services.call_teams import assert_caller_in_scope, caller_scope
from app.services.call_recordings import sign_recordings
from app.services.call_transcript import mask_transcripts
from app.services.notify import notify_user

router = APIRouter()

# Reviewing other people's calls is a manager's job; owners always pass.
require_reviewer = require_permission("team.manage")

_PAGE = 1000
_MAX_ROWS = 20000
_ID_CHUNK = 200


def _parse_range(start: str, end: str) -> tuple[str, str]:
    try:
        s, e = datetime.fromisoformat(start), datetime.fromisoformat(end)
    except ValueError:
        raise HTTPException(status_code=422, detail="start and end must be ISO dates, e.g. 2026-10-01T00:00:00+05:30")
    if e <= s:
        raise HTTPException(status_code=422, detail="end must be after start")
    return s.isoformat(), e.isoformat()


def _paged(build) -> list[dict]:
    rows: list[dict] = []
    while len(rows) < _MAX_ROWS:
        page = build().range(len(rows), len(rows) + _PAGE - 1).execute().data or []
        rows.extend(page)
        if len(page) < _PAGE:
            break
    return rows


@router.get("/leads")
async def review_leads(
    start: str = Query(..., description="Range start, ISO datetime with offset"),
    end: str = Query(..., description="Range end (exclusive), ISO datetime with offset"),
    caller_id: UUID | None = Query(None, description="Omit for every telecaller"),
    ctx: dict = Depends(require_reviewer),
):
    """Leads the telecaller owns, called or noted in the range, each with call and note totals."""
    start_iso, end_iso = _parse_range(start, end)
    db = get_supabase()
    tenant_id = ctx["tenant_id"]
    cid = str(caller_id) if caller_id else None
    scope = caller_scope(db, ctx)  # None unless a Team leader: then only their team's callers
    scope_ids: list[str] | None = None
    if scope is not None:
        if cid:
            assert_caller_in_scope(db, ctx, cid, scope)
        elif not scope:
            return {"data": [], "truncated": False}
        else:
            scope_ids = sorted(scope)

    def calls_query():
        q = (
            db.table("call_logs")
            .select("id,lead_id,caller_id,created_at,status,manual_status,duration_seconds,score,score_status,call_group,provider")
            .eq("tenant_id", tenant_id)
            .gte("created_at", start_iso)
            .lt("created_at", end_iso)
            .not_.is_("lead_id", "null")
        )
        if scope_ids:
            q = q.in_("caller_id", scope_ids)
        return (q.eq("caller_id", cid) if cid else q).order("created_at")

    def notes_query():
        q = (
            db.table("lead_notes")
            .select("id,lead_id,caller_id,created_at")
            .eq("tenant_id", tenant_id)
            .gte("created_at", start_iso)
            .lt("created_at", end_iso)
            # Anril writes an "AI Summary:" note after each scored call; only people's notes count here.
            .not_.like("content", "AI Summary:%")
        )
        if scope_ids:
            q = q.in_("caller_id", scope_ids)
        return (q.eq("caller_id", cid) if cid else q).order("created_at")

    calls = _paged(calls_query)
    notes = _paged(notes_query)

    lead_fields = "id,name,phone,segment,score,assigned_to"
    assigned: list[dict] = []
    if cid:
        assigned = _paged(
            lambda: db.table("leads").select(lead_fields)
            .eq("tenant_id", tenant_id).eq("assigned_to", cid).is_("deleted_at", "null").order("created_at")
        )
    assigned_ids = {str(l["id"]) for l in assigned}

    touched = sorted({str(r["lead_id"]) for r in calls + notes if r.get("lead_id")} - assigned_ids)
    leads = list(assigned)
    for i in range(0, len(touched), _ID_CHUNK):
        chunk = touched[i:i + _ID_CHUNK]
        leads += (
            db.table("leads").select(lead_fields)
            .eq("tenant_id", tenant_id).in_("id", chunk).is_("deleted_at", "null")
            .execute().data or []
        )

    rows = summarize_leads(calls, notes, leads, assigned_ids)
    if get_telecalling_config(tenant_id, db=db).get("calling_provider", "telecmi") == "sim_basic":
        # SIM clients get no evaluation fields (same rule as strip_evaluation).
        for r in rows:
            r.update(scored=0, score_sum=0, avg_score=None, early_exits=0, needs_review=False)
            if r["last_call"]:
                r["last_call"].update(score=None, score_status=None, call_group=None)
    return {"data": rows, "truncated": len(calls) >= _MAX_ROWS or len(notes) >= _MAX_ROWS}


@router.get("/leads/{lead_id}/calls")
async def review_lead_calls(
    lead_id: UUID,
    start: str = Query(...),
    end: str = Query(...),
    caller_id: UUID | None = Query(None),
    ctx: dict = Depends(require_reviewer),
):
    """Full call cards (recording, score, summary, transcript preview) for one lead in the range."""
    answer = await lead_call_cards(lead_id, start, end, caller_id, ctx)
    return {"data": sign_recordings(get_supabase(), answer["data"])}


async def lead_call_cards(lead_id: UUID, start: str, end: str, caller_id: UUID | None, ctx: dict) -> dict:
    """The cards behind review_lead_calls, with recording_url still the bucket path (unsigned).
    The route signs it for the player; the client MCP tool only reports has_recording."""
    start_iso, end_iso = _parse_range(start, end)
    db = get_supabase()
    tenant_id = ctx["tenant_id"]
    scope = caller_scope(db, ctx)
    if scope is not None:
        if caller_id:
            assert_caller_in_scope(db, ctx, str(caller_id), scope)
        elif not scope:
            return {"data": []}
    q = (
        db.table("call_logs")
        .select(f"{CALL_CARD_FIELDS},callers(name)")
        .eq("tenant_id", tenant_id)
        .eq("lead_id", str(lead_id))
        .gte("created_at", start_iso)
        .lt("created_at", end_iso)
    )
    if scope is not None and not caller_id:
        q = q.in_("caller_id", sorted(scope))
    if caller_id:
        q = q.eq("caller_id", str(caller_id))
    rows = q.order("created_at", desc=True).limit(50).execute().data or []
    is_sim = get_telecalling_config(tenant_id, db=db).get("calling_provider", "telecmi") == "sim_basic"
    out = strip_evaluation(mask_transcripts(rows), is_sim, keep_report=True)
    shared = _tips_shared(db, tenant_id, [str(r["id"]) for r in out if r.get("id")]) if not is_sim else set()
    for r in out:
        r["tip_shared"] = str(r.get("id")) in shared
    return {"data": out}


TIP_SHARED_ACTION = "call.tip_shared"
# 7+ digits in a row, spaces or dashes allowed between them: a phone or account number. Masked before it goes out.
_LONG_NUMBER = re.compile(r"\d(?:[\s-]*\d){6,}")


def _tips_shared(db, tenant_id: str, call_ids: list[str]) -> set[str]:
    """Which of these calls already had their tip shared (an Activity log row for this business)."""
    found: set[str] = set()
    for i in range(0, len(call_ids), _ID_CHUNK):
        rows = (
            db.table("app_audit_logs").select("target_id")
            .eq("tenant_id", tenant_id).eq("action", TIP_SHARED_ACTION).eq("target_type", "call_log")
            .in_("target_id", call_ids[i:i + _ID_CHUNK]).execute().data or []
        )
        found.update(str(r["target_id"]) for r in rows if r.get("target_id"))
    return found


def _mask_numbers(text: str) -> str:
    return _LONG_NUMBER.sub(lambda m: mask_phone(m.group(0)), text)


@router.post("/calls/{call_log_id}/share-tip")
async def share_call_tip(call_log_id: UUID, ctx: dict = Depends(require_reviewer)):
    """Send the Call Report's coach tip to that call's telecaller as one bell (in the app only, never WhatsApp).

    Once per call: the share is an Activity log row (`call.tip_shared`); when it exists, nothing is sent.
    The call's `evaluation` is never written here (the AI pipeline rewrites it as a whole)."""
    db = get_supabase()
    tenant_id = ctx["tenant_id"]
    call_id = str(call_log_id)
    res = (
        db.table("call_logs").select("id,caller_id,lead_id,evaluation")
        .eq("tenant_id", tenant_id).eq("id", call_id).maybe_single().execute()
    )
    call = res.data if res else None
    if not call:
        raise HTTPException(status_code=404, detail="Call not found")
    caller_id = call.get("caller_id")
    if not caller_id:
        raise HTTPException(status_code=409, detail="No telecaller on this call")
    assert_caller_in_scope(db, ctx, str(caller_id))  # 403 for a Team leader outside their team

    evaluation = call.get("evaluation") if isinstance(call.get("evaluation"), dict) else {}
    report = evaluation.get("report") if isinstance(evaluation.get("report"), dict) else {}
    coach = report.get("coach") if isinstance(report.get("coach"), dict) else {}
    tip = str(coach.get("tip") or "").strip()
    is_sim = get_telecalling_config(tenant_id, db=db).get("calling_provider", "telecmi") == "sim_basic"
    if not tip or is_sim:  # SIM clients get no call report, so no tip either
        raise HTTPException(status_code=409, detail="No tip on this call")

    cres = (
        db.table("callers").select("user_id,name")
        .eq("tenant_id", tenant_id).eq("id", str(caller_id)).maybe_single().execute()
    )
    caller = cres.data if cres else None
    name = (caller or {}).get("name") or "the telecaller"
    if _tips_shared(db, tenant_id, [call_id]):
        return {"shared": False, "already": True, "to": name}
    if not caller or not caller.get("user_id"):
        raise HTTPException(status_code=409, detail="This telecaller has no login yet, so the tip cannot reach them")

    # Two presses at the same moment can both get here and send two bells; nothing is lost, so that is accepted.
    record_audit_event(
        db, tenant_id=tenant_id, actor_user_id=ctx.get("user_id"), actor_role=ctx.get("role_slug") or ctx.get("role"),
        action=TIP_SHARED_ACTION, target_type="call_log", target_id=call_id, metadata={"caller_id": str(caller_id)},
    )
    lead_id = call.get("lead_id")
    notify_user(
        tenant_id,
        caller["user_id"],
        type="call_tip",
        title="A tip from your last call",
        message=_mask_numbers(tip),
        db=db,
        # The telecaller's own calling page for that customer (Call Review is for managers only).
        push_url=f"/dashboard/telecalling?lead_id={lead_id}" if lead_id else "/dashboard/telecalling",
        dedupe_lead_id=None,
    )
    return {"shared": True, "already": False, "to": name}
