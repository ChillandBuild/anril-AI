"""Coupon codes under Catalogue > Offers (docs/plans/offers.md D3). Seeing codes needs catalogue view,
changing them catalogue manage."""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from app.db.supabase import get_supabase
from app.dependencies.tenant import get_tenant_id, require_permission
from app.services import coupons

router = APIRouter(dependencies=[Depends(require_permission("catalog.view"))])
_manage = require_permission("catalog.manage")


@router.get("")
def list_codes(tenant_id: str = Depends(get_tenant_id)):
    return {"coupons": coupons.list_coupons(get_supabase(), tenant_id)}


def _save(tenant_id: str, payload: dict, ctx: dict, coupon_id: str | None = None) -> dict:
    try:
        return {"coupon": coupons.save_coupon(get_supabase(), tenant_id, payload, ctx.get("user_id"), coupon_id)}
    except coupons.CouponError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("")
def create_code(payload: dict, tenant_id: str = Depends(get_tenant_id), ctx: dict = Depends(_manage)):
    return _save(tenant_id, payload, ctx)


@router.patch("/{coupon_id}")
def update_code(coupon_id: UUID, payload: dict, tenant_id: str = Depends(get_tenant_id), ctx: dict = Depends(_manage)):
    return _save(tenant_id, payload, ctx, str(coupon_id))


@router.delete("/{coupon_id}")
def delete_code(coupon_id: UUID, tenant_id: str = Depends(get_tenant_id), ctx: dict = Depends(_manage)):
    try:
        gone = coupons.delete_coupon(get_supabase(), tenant_id, str(coupon_id))
    except coupons.CouponError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not gone:
        raise HTTPException(status_code=404, detail="That code doesn't exist")
    return {"ok": True}
