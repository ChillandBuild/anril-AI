"""Dashboard side of the WhatsApp online shop (Catalogue > Online shop tab). Public pages: shop_public.py.

router  /api/v1/shop   catalog.view to read, catalog.manage to change"""
from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool

from app.db.supabase import get_supabase
from app.dependencies.tenant import require_permission
from app.routes.catalog import _sniff_image
from app.services import payment_razorpay, qr_links
from app.services.shop_settings import ShopError, get_shop_settings, save_shop_settings

logger = logging.getLogger(__name__)
router = APIRouter()

view = require_permission("catalog.view")
manage = require_permission("catalog.manage")

_BANNER_MAX = 2 * 1024 * 1024
_BANNER_TYPES = {"jpg", "png"}
_QR_NAME = "Online shop"
_QR_FIRST_MESSAGE = "Hi"


def _categories_available(db, tenant_id: str) -> list[str]:
    """Distinct category names on Ready products, sorted."""
    rows = (db.table("catalog_items").select("attributes").eq("tenant_id", tenant_id)
            .eq("status", "ready").eq("item_type", "product").limit(5000).execute().data or [])
    names = {" ".join(str((r.get("attributes") or {}).get("category") or "").split()) for r in rows}
    return sorted(n for n in names if n)


def _cod_confirm_message(db, tenant_id: str, settings: dict) -> str | None:
    """Where WhatsApp's approval of the COD Confirm message stands (APPROVED | PENDING | MISSING | REJECTED ...),
    or None when cash on delivery is off. Until approved, customers outside the 24-hour window get a call."""
    if not settings.get("cod_enabled"):
        return None
    from app.routes.orders import _template_status
    return next((t["status"] for t in _template_status(db, tenant_id) if t["key"] == "cod_confirm"), None)


@router.get("/settings")
def get_settings(ctx: dict = Depends(view)):
    tenant_id = ctx["tenant_id"]
    settings = get_shop_settings(tenant_id)
    return {
        "settings": settings,
        "cod_confirm_message": _cod_confirm_message(get_supabase(), tenant_id, settings),
        # No customer token here: every customer gets a private link, so only the pattern is shown.
        "shop_link_example": f"{qr_links.frontend_base()}/shop/…",
        "categories_available": _categories_available(get_supabase(), tenant_id),
        # Only whether online payment works (keys or a Razorpay connection), never the values.
        "razorpay_connected": payment_razorpay.online_ready(tenant_id),
    }


@router.put("/settings")
async def put_settings(body: dict, ctx: dict = Depends(manage)):
    db, tenant_id = get_supabase(), ctx["tenant_id"]
    try:  # the save is plain database calls: off the event loop
        saved = await run_in_threadpool(save_shop_settings, db, tenant_id, body)
    except ShopError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if saved.get("cod_enabled"):
        # The COD Confirm message for customers who haven't messaged in 24 hours needs Meta's approval:
        # ask for it now (only when missing or rejected). The save stands whatever Meta says.
        from app.routes.orders import submit_missing_templates
        try:
            problems = await submit_missing_templates(db, tenant_id, keys={"cod_confirm"})
            if problems:
                logger.warning("shop cod template not submitted tenant=%s: %s", tenant_id, problems)
        except Exception as e:
            logger.warning("shop cod template submit failed tenant=%s: %s", tenant_id, e)
    return saved


@router.post("/banner")
async def upload_banner(file: UploadFile = File(...), ctx: dict = Depends(manage)):
    """Shop banner: JPG or PNG up to 2 MB. Returns {url}; the owner presses Save to use it."""
    content = await file.read(_BANNER_MAX + 1)
    if len(content) > _BANNER_MAX:
        raise HTTPException(status_code=413, detail="That picture is too big. Keep it under 2 MB.")
    sniffed = _sniff_image(content)  # what the bytes are, not what the browser claimed
    if not sniffed or sniffed[0] not in _BANNER_TYPES:
        raise HTTPException(status_code=400, detail="Pick a JPG or PNG picture.")
    ext, content_type = sniffed
    path = f"shop/{ctx['tenant_id']}/banner-{uuid.uuid4()}.{ext}"
    db = get_supabase()
    try:
        db.storage.from_("catalog-media").upload(path, content, {"content-type": content_type})
        url = db.storage.from_("catalog-media").get_public_url(path)
    except Exception:
        logger.exception("shop banner upload failed tenant=%s", ctx["tenant_id"])
        raise HTTPException(status_code=502, detail="Couldn't save the picture. Try again.")
    return {"url": url}


@router.post("/qr")
def make_counter_qr(ctx: dict = Depends(manage)):
    """The counter QR: scanning opens the shop's WhatsApp chat with "Hi". Made once, then reused.
    Returns {url, code, name}; the page draws the image from `url`."""
    db = get_supabase()
    tenant_id = ctx["tenant_id"]
    rows = db.table("qr_links").select("*").eq("tenant_id", tenant_id).eq("name", _QR_NAME).execute().data or []
    row = next((r for r in rows if not r.get("archived")), None)
    if not row:
        try:
            row = qr_links.create_link(db, tenant_id, name=_QR_NAME, first_message=_QR_FIRST_MESSAGE,
                                       place_id=None, created_by=ctx.get("user_id"))
        except qr_links.QrError as e:
            raise HTTPException(status_code=e.status_code, detail=e.message)
    return {"url": qr_links.qr_url(row["code"]), "code": row["code"], "name": row["name"]}
