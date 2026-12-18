"""Each customer's own file (services/record_files.py): attach to a lead, order or booking; list; open; delete."""
import asyncio

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile

from app.db.supabase import get_supabase
from app.dependencies.tenant import require_permission
from app.services import record_files

router = APIRouter()
MAX_READ = 50 * 1024 * 1024 + 1  # the biggest file WhatsApp takes here (a PDF); one byte more means too big


def _uuid_or_none(value: str | None) -> str | None:
    import uuid
    if not value:
        return None
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise HTTPException(status_code=400, detail="That id isn't right.")


@router.post("")
async def attach_file(file: UploadFile = File(...), lead_id: str = Form(...), deal_id: str | None = Form(None),
                      booking_id: str | None = Form(None), template_name: str | None = Form(None),
                      ctx: dict = Depends(require_permission("leads.manage"))):
    content = await file.read(MAX_READ)
    if len(content) >= MAX_READ:
        raise HTTPException(status_code=400, detail="That file is too big. A PDF can be up to 50 MB.")
    try:
        return await asyncio.to_thread(
            record_files.attach, get_supabase(), ctx["tenant_id"], content, lead_id=_uuid_or_none(lead_id),
            filename=file.filename, deal_id=_uuid_or_none(deal_id), booking_id=_uuid_or_none(booking_id),
            template_name=(template_name or "")[:80] or None, user_id=ctx.get("user_id"))
    except record_files.FileError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("")
def list_files(lead_id: str | None = Query(None), deal_id: str | None = Query(None),
               booking_id: str | None = Query(None), ctx: dict = Depends(require_permission("leads.view"))):
    try:
        return {"files": record_files.list_for(get_supabase(), ctx["tenant_id"], lead_id=_uuid_or_none(lead_id),
                                               deal_id=_uuid_or_none(deal_id), booking_id=_uuid_or_none(booking_id))}
    except record_files.FileError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/targets")
def file_targets(lead_id: str = Query(...), ctx: dict = Depends(require_permission("leads.view"))):
    """This customer's orders and bookings, for the Files card's "For" picker."""
    return record_files.targets(get_supabase(), ctx["tenant_id"], _uuid_or_none(lead_id))


@router.get("/{file_id}/link")
def file_link(file_id: str, ctx: dict = Depends(require_permission("leads.view"))):
    """A link that opens the file for 5 minutes."""
    try:
        return {"url": record_files.signed_link(get_supabase(), ctx["tenant_id"], _uuid_or_none(file_id))}
    except record_files.FileError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.delete("/{file_id}")
def delete_file(file_id: str, ctx: dict = Depends(require_permission("leads.manage"))):
    try:
        record_files.delete(get_supabase(), ctx["tenant_id"], _uuid_or_none(file_id))
    except record_files.FileError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"ok": True}
