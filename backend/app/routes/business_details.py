"""The tenant's own business details: legal name, address, GSTIN, PAN, bill series, UPI and bank
for the bill, terms, logo and signature. Printed on bills and on the monthly sales export so the
file belongs to the client, not Anril.

Seeing it: settings.view (the bank account number shows only its last 4 digits).
Changing it: settings.manage.
Bill numbers (GET/PUT /bill-numbers, the next bill and credit-note number): settings.manage AND
deals.manage, because moving a number touches the books (there is no separate bills permission)."""
import asyncio
import logging
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, UploadFile, status
from pydantic import BaseModel, Field

from app.db.supabase import get_supabase
from app.dependencies.tenant import _has_permission, get_tenant_and_role, require_permission
from app.services import bill_counters
from app.services import business_details as svc
from app.services.audit_log import record_audit_event
from app.services.bill_number_format import PREFIX_RE, format_number
from app.services.business_details import GSTIN_RE, get_business_details, save_business_details  # noqa: F401
from app.services.orders import _now, fiscal_year

logger = logging.getLogger(__name__)
router = APIRouter()
require_settings_view = require_permission("settings.view")
require_settings_manage = require_permission("settings.manage")
BILL_NUMBER_PERMISSIONS = ("settings.manage", "deals.manage")


def require_bill_numbers(ctx: dict = Depends(get_tenant_and_role)) -> dict:
    """Both settings.manage and deals.manage (the owner has both)."""
    missing = [p for p in BILL_NUMBER_PERMISSIONS if not _has_permission(ctx, p)]
    if missing:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Permission required: {', '.join(missing)}")
    return ctx


class BusinessProfileIn(BaseModel):
    """Every field is optional: only what is sent changes."""
    legal_name: str | None = Field(None, max_length=200)
    bill_name: str | None = Field(None, max_length=120)
    address: str | None = Field(None, max_length=400)
    city: str | None = Field(None, max_length=100)
    state: str | None = Field(None, max_length=100)
    state_code: str | None = Field(None, max_length=2)
    pincode: str | None = Field(None, max_length=12)
    gstin: str | None = Field(None, max_length=15)
    pan: str | None = Field(None, max_length=10)
    gst_type: str | None = Field(None, max_length=12)
    email: str | None = Field(None, max_length=200)
    phone: str | None = Field(None, max_length=32)
    prices_include_gst: bool | None = None
    bill_prefix: str | None = Field(None, max_length=6)
    licence_number: str | None = Field(None, max_length=60)
    terms: str | None = Field(None, max_length=1000)
    upi_id: str | None = Field(None, max_length=80)
    bank_account_name: str | None = Field(None, max_length=120)
    bank_name: str | None = Field(None, max_length=120)
    bank_ifsc: str | None = Field(None, max_length=11)
    bank_account_number: str | None = Field(None, max_length=24)
    credit_note_prefix: str | None = Field(None, max_length=6)


class BillNumberIn(BaseModel):
    series: Literal["bill", "credit_note"]
    next_number: int


def _answer(profile: dict, ctx: dict, db=None) -> dict:
    """What the screen gets: the profile (bank number masked unless the viewer can manage) plus
    short-lived links to the logo and signature."""
    out = svc.view_for(profile, _has_permission(ctx, "settings.manage"))
    out["logo_url"] = svc.brand_image_url(profile, "logo", db) if out["has_logo"] else None
    out["signature_url"] = svc.brand_image_url(profile, "signature", db) if out["has_signature"] else None
    return out


@router.get("")
def read_profile(ctx: dict = Depends(require_settings_view)):
    return _answer(get_business_details(ctx["tenant_id"]), ctx)


@router.get("/status")
def read_status(ctx: dict = Depends(require_settings_manage)):
    """For Home's "Finish your business details" card: how many of name, address, phone and GSTIN are filled in.
    Only people who can change settings may ask (anyone else gets 403 and sees no card)."""
    return svc.business_details_status(ctx["tenant_id"], get_supabase())


@router.put("")
def update_profile(
    payload: BusinessProfileIn, ctx: dict = Depends(require_settings_manage), background_tasks: BackgroundTasks = None,
):
    tenant_id = ctx["tenant_id"]
    db = get_supabase()
    try:
        before = get_business_details(tenant_id, db)
        merged = svc.clean_update(before, payload.model_dump(exclude_unset=True))
    except svc.BusinessDetailsError as e:
        raise HTTPException(status_code=400, detail=str(e))
    try:
        saved = save_business_details(tenant_id, merged, db)
    except Exception as e:
        logger.error(f"business_details save failed for tenant {tenant_id}: {e}")
        raise HTTPException(status_code=500, detail="Couldn't save your business details — please try again")
    changed = sorted(k for k in svc.EDITABLE_FIELDS if before.get(k) != saved.get(k))
    if changed:
        record_audit_event(
            db, tenant_id=tenant_id, actor_user_id=ctx.get("user_id"), actor_role=ctx.get("role"),
            action="business_details.updated", target_type="business_details",
            metadata={"fields": changed},
        )
        if "phone" in changed and background_tasks is not None:  # the phone is something the Profile and files must agree with
            from app.services import consistency

            background_tasks.add_task(consistency.run_check_safely, tenant_id)
    return _answer(saved, ctx, db)


async def _read_image(file: UploadFile) -> tuple[bytes, str]:
    content = await file.read(svc.MAX_IMAGE_BYTES + 1)
    return content, file.content_type or ""


@router.post("/image/{kind}")
async def upload_image(kind: str, file: UploadFile = File(...), ctx: dict = Depends(require_settings_manage)):
    """kind is 'logo' or 'signature'. PNG, JPG or WEBP, up to 1 MB."""
    content, mime = await _read_image(file)
    db = get_supabase()
    try:
        saved = await asyncio.to_thread(svc.save_brand_image, ctx["tenant_id"], kind, content, mime, db)
    except svc.BusinessDetailsError as e:
        raise HTTPException(status_code=400, detail=str(e))
    record_audit_event(
        db, tenant_id=ctx["tenant_id"], actor_user_id=ctx.get("user_id"), actor_role=ctx.get("role"),
        action="business_details.updated", target_type="business_details", metadata={"fields": [kind]},
    )
    return _answer(saved, ctx, db)


@router.delete("/image/{kind}")
async def delete_image(kind: str, ctx: dict = Depends(require_settings_manage)):
    db = get_supabase()
    try:
        saved = await asyncio.to_thread(svc.remove_brand_image, ctx["tenant_id"], kind, db)
    except svc.BusinessDetailsError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return _answer(saved, ctx, db)


# ── bill numbers ─────────────────────────────────────────────────────────────────

def _bill_numbers(tenant_id: str, db) -> dict:
    """The next bill and credit-note number for this financial year, with how each will read."""
    fy = fiscal_year(_now())
    profile = get_business_details(tenant_id, db)
    bill_prefix = profile.get("bill_prefix") or ""
    bill_prefix = bill_prefix if PREFIX_RE.match(bill_prefix) else ""
    cn_prefix = bill_counters.credit_note_prefix(tenant_id, db)
    bill_next = bill_counters.read_next(db, tenant_id, "bill", fy)
    cn_next = bill_counters.read_next(db, tenant_id, "credit_note", fy)
    return {
        "fy": fy,
        "bill": {"prefix": bill_prefix, "next": bill_next, "sample": format_number(bill_prefix, fy, bill_next)},
        "credit_note": {"prefix": cn_prefix, "next": cn_next,
                        "sample": bill_counters.format_credit_note(cn_prefix, fy, cn_next)},
    }


@router.get("/bill-numbers")
def read_bill_numbers(ctx: dict = Depends(require_bill_numbers)):
    return _bill_numbers(ctx["tenant_id"], get_supabase())


@router.put("/bill-numbers")
def update_bill_numbers(payload: BillNumberIn, ctx: dict = Depends(require_bill_numbers)):
    """Move the next bill or credit-note number up. A number at or below one already given is a
    plain 400; the same number as now changes nothing."""
    tenant_id = ctx["tenant_id"]
    db = get_supabase()
    try:
        bill_counters.set_next(
            db, tenant_id, payload.series, fiscal_year(_now()), payload.next_number,
            actor_user_id=ctx.get("user_id"), actor_role=ctx.get("role"),
        )
    except bill_counters.BillNumberError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return _bill_numbers(tenant_id, db)
