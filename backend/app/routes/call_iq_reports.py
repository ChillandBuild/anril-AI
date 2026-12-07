"""v9.2 #21 Call IQ: Live, Evaluation, Results (read-only), plus Move leads from the Live board (wave 4 P90)."""
import asyncio
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from app.db.supabase import get_supabase
from app.dependencies.tenant import require_any_permission, require_permission
from app.services import call_iq_reports as svc
from app.services import call_lists
from app.services.audit_log import record_audit_event
from app.services.call_teams import caller_scope
from app.services.caller_leave import move_open_leads

router = APIRouter()


@router.get("/live")
async def live(ctx: dict = Depends(require_any_permission("team.view", "telecalling.view"))):
    """Each telecaller now: on a call, on a break, free, or off. A telecaller sees only themself."""
    return await asyncio.to_thread(svc.live, get_supabase(), ctx)


@router.get("/evaluation")
async def evaluation(period: str = Query("7d"), ctx: dict = Depends(require_permission("team.view"))):
    if period not in svc.EVAL_DAYS:
        raise HTTPException(status_code=400, detail="period must be 7d or 30d.")
    return await asyncio.to_thread(svc.evaluation, get_supabase(), ctx, period)


@router.get("/results")
async def results(period: str = Query("today"), ctx: dict = Depends(require_permission("team.view"))):
    """Calls, orders and money per telecaller. Money (revenue_paise) only for people who may see deals."""
    if period not in svc.RESULT_DAYS:
        raise HTTPException(status_code=400, detail="period must be today, 7d, 30d or month.")
    return await asyncio.to_thread(svc.results, get_supabase(), ctx, period)


class MoveLeadsBody(BaseModel):
    from_caller_id: UUID
    to_caller_id: UUID | None = None  # None = share evenly among the others


MOVE_METHOD = "live_board"
MOVE_REASON = "manual"


def _move_leads(db, ctx: dict, from_id: str, to_id: str | None) -> dict:
    tenant_id = ctx["tenant_id"]
    scope = caller_scope(db, ctx)  # None = everyone; a Team leader = their team + themself
    if scope is not None and (from_id not in scope or (to_id is not None and to_id not in scope)):
        raise HTTPException(status_code=403, detail="That person is not in your team.")
    wanted = [from_id] + ([to_id] if to_id else [])
    found = {
        str(r["id"]) for r in (
            db.table("callers").select("id").eq("tenant_id", tenant_id).eq("active", True)
            .in_("id", wanted).execute().data or []
        )
    }
    if any(i not in found for i in wanted):
        raise HTTPException(status_code=404, detail="Telecaller not found")

    def audit(done: dict) -> None:
        record_audit_event(
            db, tenant_id=tenant_id, actor_user_id=ctx.get("user_id"), actor_role=ctx.get("role_slug") or ctx.get("role"),
            action="leads.move", target_type="caller", target_id=from_id,
            metadata={"moved": done["moved"], "to": done["to"], "method": MOVE_METHOD},
        )

    # the audit row is written once, even if a later chunk fails
    return move_open_leads(
        db, tenant_id, from_id, to_caller_id=to_id, method=MOVE_METHOD, reason=MOVE_REASON, allowed=scope,
        on_moved=audit,
    )


@router.post("/move-leads")
async def move_leads(body: MoveLeadsBody, ctx: dict = Depends(require_permission("team.manage"))):
    """Hand one telecaller's open leads to a chosen person, or share them evenly. Only changes who owns the
    lead (Assignment Log + Activity log); never messages a customer. A Team leader stays inside their team."""
    from_id = str(body.from_caller_id)
    to_id = str(body.to_caller_id) if body.to_caller_id else None
    if to_id == from_id:
        raise HTTPException(status_code=400, detail="Pick someone else")
    return await asyncio.to_thread(_move_leads, get_supabase(), ctx, from_id, to_id)


@router.get("/lists")
async def lists(ctx: dict = Depends(require_any_permission("team.view", "telecalling.view"))):
    """Leads to call: lists that fill themselves, each with its count, who holds them and the top 20 rows."""
    return await asyncio.to_thread(call_lists.leads_to_call, get_supabase(), ctx)


class GiveListBody(BaseModel):
    to_caller_id: UUID | None = None  # None = share evenly among the others


def _give_list(db, ctx: dict, key: str, to_id: str | None) -> dict:
    tenant_id = ctx["tenant_id"]
    scope = caller_scope(db, ctx)
    if to_id is not None:
        if scope is not None and to_id not in scope:
            raise HTTPException(status_code=403, detail="That person is not in your team.")
        found = db.table("callers").select("id").eq("tenant_id", tenant_id).eq("active", True).eq("id", to_id).execute().data
        if not found:
            raise HTTPException(status_code=404, detail="Telecaller not found")
    def audit(done: dict) -> None:
        record_audit_event(
            db, tenant_id=tenant_id, actor_user_id=ctx.get("user_id"), actor_role=ctx.get("role_slug") or ctx.get("role"),
            action="leads.move", target_type="call_list", target_id=key,
            metadata={"moved": done["moved"], "to": done["to"], "method": call_lists.GIVE_METHOD, "list": key},
        )

    return call_lists.give_list(db, ctx, key, to_id, scope, on_moved=audit)


@router.post("/lists/{key}/give")
async def give_list(key: str, body: GiveListBody, ctx: dict = Depends(require_permission("team.manage"))):
    """Give a whole list (the leads nobody holds too) to one person, or share it evenly. Only changes who owns
    the lead (Assignment Log + Activity log); never messages a customer. A Team leader stays inside their team."""
    if key not in call_lists.LIST_KEYS:
        raise HTTPException(status_code=404, detail="List not found")
    to_id = str(body.to_caller_id) if body.to_caller_id else None
    return await asyncio.to_thread(_give_list, get_supabase(), ctx, key, to_id)
