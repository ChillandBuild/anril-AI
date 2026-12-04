import asyncio
import logging
import mimetypes
import re
from urllib.parse import quote
from uuid import UUID
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from app.db.supabase import get_supabase
from app.services import media_store
from app.services.actor import sender_fields
from app.services.outbound_router import reply_number_for
from app.dependencies.tenant import require_permission
from app.services.meta_cloud import (
    download_media_from_meta,
    upload_media_to_meta,
    send_media_message,
    get_wa_type_for_mime,
)

logger = logging.getLogger(__name__)
router = APIRouter()
require_conversations_reply = require_permission("conversations.reply")
require_conversations_view = require_permission("conversations.view")

# Max file sizes in bytes
_MAX_IMAGE_BYTES = 5 * 1024 * 1024       # 5 MB
_MAX_AUDIO_BYTES = 16 * 1024 * 1024      # 16 MB
_MAX_VIDEO_BYTES = 16 * 1024 * 1024      # 16 MB
_MAX_DOCUMENT_BYTES = 100 * 1024 * 1024  # 100 MB

_TYPE_LIMITS = {
    "image": _MAX_IMAGE_BYTES,
    "audio": _MAX_AUDIO_BYTES,
    "video": _MAX_VIDEO_BYTES,
    "document": _MAX_DOCUMENT_BYTES,
}

_ALLOWED_MIME_TYPES = {
    # Images
    "image/jpeg", "image/jpg", "image/png", "image/webp",
    # Documents
    "application/pdf",
    "application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-powerpoint",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "text/plain", "text/csv",
    # Audio
    "audio/ogg", "audio/mpeg", "audio/mp3", "audio/aac",
    "audio/amr", "audio/wav", "audio/webm",
    # Video
    "video/mp4", "video/3gpp",
}


@router.post("/{lead_id}/send-media")
async def send_media_to_lead(
    lead_id: UUID,
    file: UploadFile = File(...),
    caption: str = Form(""),
    ctx: dict = Depends(require_conversations_reply),
):
    """
    Upload a file and send it as a WhatsApp media message to a lead.
    Supports: images (JPG, PNG, WEBP), documents (PDF, DOCX, XLSX, PPTX, CSV, TXT),
              audio (MP3, OGG, AAC, WAV, AMR), video (MP4).
    """
    tenant_id = ctx["tenant_id"]
    db = get_supabase()

    # --- Fetch lead ---
    lead = (
        db.table("leads")
        .select("phone,source,last_inbound_phone_number_id")
        .eq("id", str(lead_id))
        .eq("tenant_id", tenant_id)
        .maybe_single()
        .execute()
    )
    if not lead or not lead.data:
        raise HTTPException(status_code=404, detail="Lead not found")
    if lead.data.get("source") == "instagram":
        raise HTTPException(status_code=400, detail="Media sending is only supported for WhatsApp leads")

    phone = lead.data.get("phone")
    if not phone:
        raise HTTPException(status_code=400, detail="Lead has no phone number")

    # --- Validate file ---
    filename = file.filename or "upload"
    mime_type = file.content_type or ""
    if not mime_type:
        guessed, _ = mimetypes.guess_type(filename)
        mime_type = guessed or "application/octet-stream"

    # Normalise mime type (strip charset etc.)
    mime_type = mime_type.lower().split(";")[0].strip()

    if mime_type not in _ALLOWED_MIME_TYPES:
        raise HTTPException(
            status_code=415,
            detail=f"Unsupported file type '{mime_type}'. Allowed: images (PNG/JPG/WEBP), "
                   "documents (PDF/DOCX/XLSX/PPTX/CSV/TXT), audio (MP3/OGG/WAV/AAC), video (MP4).",
        )

    wa_type = get_wa_type_for_mime(mime_type)

    # Read file bytes
    file_bytes = await file.read()
    file_size = len(file_bytes)
    size_limit = _TYPE_LIMITS.get(wa_type, _MAX_DOCUMENT_BYTES)
    if file_size > size_limit:
        raise HTTPException(
            status_code=413,
            detail=f"File too large: {round(file_size / 1024 / 1024, 1)} MB. "
                   f"Limit for {wa_type} is {round(size_limit / 1024 / 1024)} MB.",
        )
    if file_size == 0:
        raise HTTPException(status_code=400, detail="Empty file")

    # This business's own credentials, from the number the customer wrote to (else the primary).
    # The upload goes to the same number that sends it.
    from_number = reply_number_for(db, tenant_id, lead.data.get("last_inbound_phone_number_id"))

    # --- Upload to Meta ---
    try:
        media_id = await upload_media_to_meta(
            file_bytes=file_bytes,
            mime_type=mime_type,
            filename=filename,
            phone_number_id=from_number,
            tenant_id=tenant_id,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Media upload to Meta failed: %s", e)
        raise HTTPException(status_code=502, detail=f"Media upload failed: {e}")

    # --- Send via WhatsApp ---
    try:
        result = await send_media_message(
            to_number=phone,
            media_id=media_id,
            wa_type=wa_type,
            filename=filename if wa_type == "document" else None,
            caption=caption.strip() if caption else None,
            phone_number_id=from_number,
            tenant_id=tenant_id,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Media send failed: %s", e)
        raise HTTPException(status_code=502, detail=f"WhatsApp send failed: {e}")

    meta_msg_id = (result.get("messages") or [{}])[0].get("id")
    # Keep our own copy: Meta deletes uploaded media after about 30 days (best effort).
    await asyncio.to_thread(media_store.save, db, tenant_id, media_id, file_bytes, mime_type, wa_type)

    # --- Store in DB ---
    content_text = caption.strip() if caption else f"[{wa_type}: {filename}]"
    row = db.table("messages").insert({
        "lead_id": str(lead_id),
        "tenant_id": tenant_id,
        "direction": "outbound",
        "channel": "whatsapp",
        "content": content_text,
        "is_ai_generated": False,
        "meta_message_id": meta_msg_id,
        "media_url": f"meta:{media_id}",   # Reference to Meta-hosted media
        "media_type": wa_type,
        "media_filename": filename,
        "media_mime_type": mime_type,
        **sender_fields(db, ctx),
    }).execute()

    return row.data[0] if row.data else {"sent": True, "media_id": media_id, "wa_type": wa_type}


# Shown in the page (inline): pictures, video and sound. Every other type -- PDF, Office, text, and
# anything a customer labels oddly (html, svg) -- always downloads, so a file someone sent can never
# run as a page on our domain.
_INLINE = re.compile(r"^(image/(jpeg|png|webp|gif)|video/[a-z0-9.+-]+|audio/[a-z0-9.+-]+)$")
_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9 ._()-]+")
_GONE = "No longer available. WhatsApp keeps files about a week."


def _safe_filename(name: str | None, mime: str) -> str:
    """One plain line for Content-Disposition: no quotes, slashes or line breaks; never empty."""
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    clean = _UNSAFE_NAME.sub("_", base).strip(" .")[:120]
    return clean or f"file{mimetypes.guess_extension(mime) or ''}"


def _file_response(data: bytes, mime: str, name: str | None, download: bool) -> Response:
    mime = (mime or "application/octet-stream").split(";")[0].strip().lower() or "application/octet-stream"
    inline = not download and bool(_INLINE.match(mime))
    safe = _safe_filename(name, mime)
    disposition = f'{"inline" if inline else "attachment"}; filename="{safe}"'
    if name and name != safe:
        disposition += f"; filename*=UTF-8''{quote(name.replace(chr(13), '').replace(chr(10), ''), safe='')}"
    return Response(content=data, media_type=mime, headers={
        "Cache-Control": "private, max-age=3600",
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": disposition,
    })


@router.get("/{lead_id}/messages/{message_id}/media")
async def message_media(lead_id: UUID, message_id: UUID, download: bool = Query(False),
                        ctx: dict = Depends(require_conversations_view)):
    """View or download a file in the chat (photo, video, document, voice note, sticker). Our copy
    (services/media_store, saved on arrival) comes first. A WhatsApp file with no copy is fetched from
    Meta, which keeps received media about a week (seen live 29 Nov); after that 410. Instagram /
    Facebook files ("store:<key>") exist only as our copy."""
    db = get_supabase()
    tenant_id = ctx["tenant_id"]
    lead = (db.table("leads").select("id,assigned_to").eq("id", str(lead_id)).eq("tenant_id", tenant_id)
            .is_("deleted_at", "null").limit(1).execute()).data or []
    if not lead or (ctx.get("role") == "caller" and ctx.get("caller_id") and lead[0].get("assigned_to") != ctx["caller_id"]):
        raise HTTPException(status_code=404, detail="File not found")
    rows = (db.table("messages").select("media_url,media_type,media_mime_type,media_filename").eq("id", str(message_id))
            .eq("lead_id", str(lead_id)).eq("tenant_id", tenant_id).limit(1).execute()).data or []
    row = rows[0] if rows else {}
    media_url, media_type = row.get("media_url") or "", row.get("media_type") or ""
    scheme, _, key = media_url.partition(":")
    if not media_type or scheme not in ("meta", "store") or not key:
        raise HTTPException(status_code=404, detail="File not found")
    name, mime = row.get("media_filename"), row.get("media_mime_type") or ""
    kept = await asyncio.to_thread(media_store.load, db, tenant_id, key, media_type)
    if kept:
        return _file_response(kept, mime, name, download)
    if scheme == "store":
        raise HTTPException(status_code=410, detail="No longer available.")
    # One download per file, kept when it lands (WhatsApp deletes it after about a week). WhatsApp's
    # file server can trickle (seen 4 Dec: a 6.6 MB PDF at ~2 KB/s), so the chat waits a short
    # while and is told to try again; the download carries on and the next try is served our copy.
    task = _fetching.get((tenant_id, key))
    if task is None:
        task = asyncio.ensure_future(_fetch_and_keep(db, tenant_id, key, media_type))
        _fetching[(tenant_id, key)] = task
        task.add_done_callback(lambda _t, k=(tenant_id, key): _fetching.pop(k, None))
    try:
        data, meta_mime = await asyncio.wait_for(asyncio.shield(task), _META_WAIT_SECONDS)
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail="WhatsApp is sending this file slowly. Try again in a minute.")
    except HTTPException:
        raise HTTPException(status_code=410, detail=_GONE)
    except Exception:
        logger.exception("Chat file download failed for message %s", message_id)
        raise HTTPException(status_code=502, detail="Couldn't get the file from WhatsApp. Try again.")
    return _file_response(data, mime or meta_mime, name, download)


_META_WAIT_SECONDS = 25
_fetching: dict[tuple[str, str], asyncio.Future] = {}


async def _fetch_and_keep(db, tenant_id: str, key: str, media_type: str) -> tuple[bytes, str]:
    data, mime, _ = await asyncio.wait_for(download_media_from_meta(key, tenant_id=tenant_id),
                                           media_store.META_DEADLINE_SECONDS)
    await asyncio.to_thread(media_store.save, db, tenant_id, key, data, mime, media_type)
    return data, mime
