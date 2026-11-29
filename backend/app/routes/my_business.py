"""My business: Payments & advance and Target & profit (Settings > My business).

  GET /my-business/payments  read-only explanation of refunds, reminders and ways to pay
  GET /my-business/target    the target, a suggestion, and this month so far
  PUT /my-business/target    owner only; also saves "Only I can see cost price and profit"
                             (costs_owner_only, services/cost_privacy.py) when it is sent

The advance rule is NOT here: the page reads and saves it through /orders/advance-rule.
"""
import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.db.supabase import get_supabase
from app.dependencies.tenant import _has_permission, get_tenant_and_role, require_any_permission
from app.services import cost_privacy, payments_overview, sales_target
from app.services.audit_log import record_audit_event

logger = logging.getLogger(__name__)
router = APIRouter()
require_settings_view = require_any_permission("settings.view", "settings.manage")


def require_target_owner(ctx: dict = Depends(get_tenant_and_role)) -> dict:
    if ctx.get("role") != "owner":
        raise HTTPException(status_code=403, detail="Only the owner can set the target.")
    return ctx


@router.get("/payments")
def get_payments(ctx: dict = Depends(require_settings_view)):
    return payments_overview.overview(get_supabase(), ctx["tenant_id"])


class TargetIn(BaseModel):
    monthly_paise: int | None = Field(None)
    months: dict[str, int] = Field(default_factory=dict)
    show_team: bool = False
    # "Only I can see cost price and profit": None (left out) keeps what is saved.
    costs_owner_only: bool | None = None


@router.get("/target")
def get_target(ctx: dict = Depends(require_settings_view)):
    # Rupees of money in are for the owner and people who can see Orders; others get target and % only.
    sees_money = ctx.get("role") == "owner" or _has_permission(ctx, "deals.view")
    db = get_supabase()
    return {**sales_target.overview(db, ctx["tenant_id"], sees_money=sees_money),
            "costs_owner_only": cost_privacy.owner_only_on(db, ctx["tenant_id"])}


@router.put("/target")
def put_target(payload: TargetIn, ctx: dict = Depends(require_target_owner)):
    db = get_supabase()
    try:
        sales_target.save_target(db, ctx["tenant_id"], payload.model_dump(exclude={"costs_owner_only"}))
    except sales_target.TargetError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.warning("sales target: save failed for tenant %s: %s", ctx["tenant_id"], e)
        raise HTTPException(status_code=503, detail="Could not save the target right now. Please try again.")
    if payload.costs_owner_only is not None:
        _save_cost_switch(db, ctx, payload.costs_owner_only)
    return {**sales_target.overview(db, ctx["tenant_id"]),
            "costs_owner_only": cost_privacy.owner_only_on(db, ctx["tenant_id"])}


def _save_cost_switch(db, ctx: dict, on: bool) -> None:
    """Owner only (the route's require_target_owner). The Activity log gets a row only when it changes,
    so saving the page again does not repeat it. If the saved value can't be read first, no row is
    written (the change can't be told from a repeat save)."""
    try:
        row = (db.table("app_settings").select("value").eq("tenant_id", ctx["tenant_id"])
               .eq("key", cost_privacy.SETTING_KEY).limit(1).execute().data or [])
        was = cost_privacy.parse_owner_only(row[0].get("value")) if row else False
    except Exception as e:
        logger.warning("cost privacy: could not read the old switch for tenant %s: %s", ctx["tenant_id"], e)
        was = None
    try:
        cost_privacy.set_owner_only(db, ctx["tenant_id"], on)
    except Exception as e:
        logger.warning("cost privacy: save failed for tenant %s: %s", ctx["tenant_id"], e)
        raise HTTPException(status_code=503, detail="Could not save the cost price switch right now. Please try again.")
    if was is not None and was != on:
        record_audit_event(db, tenant_id=ctx["tenant_id"], actor_user_id=ctx.get("user_id"), actor_role=ctx.get("role"),
                           action="settings.cost_privacy", target_type="app_settings", target_id=cost_privacy.SETTING_KEY,
                           metadata={"on": on})
