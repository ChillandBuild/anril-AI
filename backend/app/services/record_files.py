"""Each customer's own file (Set up templates, phase 5; migration 407).

A file is attached to a lead, and optionally to one of its orders (deals) or bookings: Kavitha's invoice on order
D-1047. A template whose header_source is "record" carries that file at send time instead of one stored file.

Kept private: bucket customer-files, path <tenant_id>/<yyyy>/<mm>/<uuid>.<ext>, read only by the backend; the
dashboard gets a 5-minute signed link. The type is read from the file's own bytes (catalog_files.check_upload).

Sending: Meta needs the file uploaded under the number that sends it (an id from another number may not resolve),
and keeps an upload 30 days. So the id is kept per (file, number) for 29 days and reused, and a failed upload is
retried 3 times (1 s, 5 s, 25 s) when Meta is busy or down; a refusal (a bad file) fails at once.

Files are deleted a year after upload (Prem, 18 Dec 2026): sweep_expired runs daily."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

BUCKET = "customer-files"
MEDIA_REUSE = timedelta(days=29)
RETRY_DELAYS = (1, 5, 25)
SIGNED_SECONDS = 300
SWEEP_BATCH = 200
EXT = {"application/pdf": "pdf", "image/jpeg": "jpg", "image/png": "png", "video/mp4": "mp4", "video/3gpp": "3gp"}
_UNSAFE = re.compile(r"[^\w.\- ()]+", re.UNICODE)


class FileError(ValueError):
    """Something the person can fix; routes turn it into a 400."""


class NoFile(LookupError):
    """No file for this customer: the message is not sent (never the template's sample instead)."""
    reason = "no_file"

    def __init__(self, message: str = "No file attached for this customer."):
        super().__init__(message)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def clean_filename(name: str | None, mime: str) -> str:
    """What the customer sees on a PDF: the name without folders or odd characters, with the right ending."""
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    base = _UNSAFE.sub("", base).strip(" .")[:100] or "file"
    ext = EXT[mime]
    if not base.lower().endswith("." + ext):
        base = f"{base.rsplit('.', 1)[0] if '.' in base else base}.{ext}"
    return base


def _owner_ok(db, tenant_id: str, lead_id: str, deal_id: str | None, booking_id: str | None) -> None:
    lead = db.table("leads").select("id").eq("id", lead_id).eq("tenant_id", tenant_id).limit(1).execute().data
    if not lead:
        raise FileError("That customer isn't in this business.")
    for table, rid in (("deals", deal_id), ("bookings", booking_id)):
        if not rid:
            continue
        row = (db.table(table).select("id,lead_id").eq("id", rid).eq("tenant_id", tenant_id).limit(1).execute()).data
        if not row or row[0].get("lead_id") != lead_id:
            raise FileError("That order or booking isn't this customer's.")


def attach(db, tenant_id: str, content: bytes, *, lead_id: str, filename: str | None, deal_id: str | None = None,
           booking_id: str | None = None, template_name: str | None = None, source: str = "upload",
           user_id: str | None = None) -> dict:
    """Store one file for a customer. Raises FileError for a file WhatsApp can't carry."""
    from app.services.catalog_files import FileError as CatalogFileError, check_upload
    try:
        kind, mime = check_upload(content)
    except CatalogFileError as exc:
        raise FileError(str(exc)) from exc
    _owner_ok(db, tenant_id, lead_id, deal_id, booking_id)
    now = _now()
    path = f"{tenant_id}/{now:%Y}/{now:%m}/{uuid.uuid4().hex}.{EXT[mime]}"
    db.storage.from_(BUCKET).upload(path, content, {"content-type": mime})
    row = {"tenant_id": tenant_id, "lead_id": lead_id, "deal_id": deal_id, "booking_id": booking_id, "kind": kind,
           "mime_type": mime, "size_bytes": len(content), "filename": clean_filename(filename, mime),
           "sha256": hashlib.sha256(content).hexdigest(), "storage_path": path,
           "template_name": (template_name or "").strip() or None, "source": source, "created_by": user_id}
    try:
        saved = db.table("record_files").insert(row).execute().data or [row]
    except Exception:
        db.storage.from_(BUCKET).remove([path])  # no row, no orphan file
        raise
    return view(saved[0])


def view(row: dict) -> dict:
    keep = ("id", "lead_id", "deal_id", "booking_id", "kind", "mime_type", "size_bytes", "filename", "template_name",
            "source", "created_at", "delete_after")
    return {k: row.get(k) for k in keep}


def _live(db, tenant_id: str):
    return db.table("record_files").select("*").eq("tenant_id", tenant_id).is_("deleted_at", "null")


def list_for(db, tenant_id: str, *, lead_id: str | None = None, deal_id: str | None = None,
             booking_id: str | None = None) -> list[dict]:
    q = _live(db, tenant_id)
    for col, val in (("lead_id", lead_id), ("deal_id", deal_id), ("booking_id", booking_id)):
        if val:
            q = q.eq(col, val)
    if not (lead_id or deal_id or booking_id):
        raise FileError("Say whose files to list.")
    return [view(r) for r in (q.order("created_at", desc=True).limit(100).execute().data or [])]


def signed_link(db, tenant_id: str, file_id: str) -> str:
    row = _one(db, tenant_id, file_id)
    res = db.storage.from_(BUCKET).create_signed_url(row["storage_path"], SIGNED_SECONDS)
    return (res or {}).get("signedURL") or (res or {}).get("signedUrl") or ""


def _one(db, tenant_id: str, file_id: str) -> dict:
    rows = _live(db, tenant_id).eq("id", file_id).limit(1).execute().data or []
    if not rows:
        raise FileError("That file isn't there any more.")
    return rows[0]


def delete(db, tenant_id: str, file_id: str) -> None:
    row = _one(db, tenant_id, file_id)
    try:
        _forget(db, [row])
    except Exception as exc:
        raise FileError("Couldn't delete that file just now. Try again.") from exc


def _forget(db, rows: list[dict]) -> None:
    """Remove the stored files, mark the rows deleted and drop Meta's ids (Meta deletes its copy after 30 days)."""
    if not rows:
        return
    try:
        db.storage.from_(BUCKET).remove([r["storage_path"] for r in rows])
    except Exception:
        # Not marked deleted: the nightly sweep tries these again rather than leaving the file stored forever.
        logger.exception("record files: storage remove failed for %d files", len(rows))
        raise
    ids = [r["id"] for r in rows]
    db.table("record_files").update({"deleted_at": _now().isoformat()}).in_("id", ids).execute()
    db.table("record_file_media").delete().in_("file_id", ids).execute()


def sweep_expired(db, now: datetime | None = None) -> int:
    """Daily: delete files a year old (delete_after passed), a batch at a time. Returns how many."""
    rows = (db.table("record_files").select("id,storage_path").is_("deleted_at", "null")
            .lt("delete_after", (now or _now()).isoformat()).limit(SWEEP_BATCH).execute()).data or []
    _forget(db, rows)
    return len(rows)


def sweep_all_expired(db, now: datetime | None = None) -> int:
    """The nightly job: batches until none are left (or 50 batches, 10,000 files; the rest go tomorrow)."""
    total = 0
    for _ in range(50):
        n = sweep_expired(db, now)
        total += n
        if n < SWEEP_BATCH:
            break
    if total:
        logger.info("record files: deleted %d files a year old", total)
    return total


def pick(db, tenant_id: str, *, lead_id: str | None, template_name: str, deal_id: str | None = None,
         booking_id: str | None = None) -> dict | None:
    """The file for this message. Only this order's or booking's files, or files on the customer themself;
    never a file from another order (last month's invoice must not go with today's). A file on the customer
    goes with a message about one order or booking only when marked for that message. Within those: one marked
    for this message beats one for any message, the order's or booking's beats the customer's, newest wins."""
    if not lead_id:
        return None
    rows = _live(db, tenant_id).eq("lead_id", lead_id).order("created_at", desc=True).limit(100).execute().data or []

    def fits(r):
        own = (deal_id and r.get("deal_id") == deal_id) or (booking_id and r.get("booking_id") == booking_id)
        loose = not r.get("deal_id") and not r.get("booking_id")
        if loose and (deal_id or booking_id):
            # About one order or booking: a file on the customer goes only if it was marked for this message,
            # so last month's loose invoice never rides along with today's order.
            return r.get("template_name") == template_name
        return (own or loose) and r.get("template_name") in (None, template_name)

    def rank(r):
        own = bool((deal_id and r.get("deal_id") == deal_id) or (booking_id and r.get("booking_id") == booking_id))
        return (r.get("template_name") == template_name, own)

    found = [r for r in rows if fits(r)]
    return max(found, key=rank) if found else None  # max keeps the first (newest) of equal rank


def _retryable(exc: Exception) -> bool:
    code = getattr(exc, "status_code", None)
    return code is None or code == 429 or code >= 500


async def media_id_for(db, tenant_id: str, row: dict, phone_number_id: str, *, sleep=asyncio.sleep) -> str:
    """Meta's id for this file on this sending number: reused for 29 days, else uploaded (with retries)."""
    from app.services.meta_cloud import upload_media_to_meta
    now = _now()
    cached = (db.table("record_file_media").select("media_id,expires_at").eq("file_id", row["id"])
              .eq("phone_number_id", phone_number_id).limit(1).execute()).data or []
    if cached and str(cached[0]["expires_at"]) > now.isoformat():
        return cached[0]["media_id"]
    content = await asyncio.to_thread(db.storage.from_(BUCKET).download, row["storage_path"])
    for attempt, delay in enumerate((0, *RETRY_DELAYS)):
        if delay:
            await sleep(delay)
        try:
            media_id = await upload_media_to_meta(content, row["mime_type"], row["filename"],
                                                  phone_number_id=phone_number_id, tenant_id=tenant_id)
            break
        except Exception as exc:
            if attempt == len(RETRY_DELAYS) or not _retryable(exc):
                raise
            logger.warning("record files: upload try %d failed (%s), trying again", attempt + 1, type(exc).__name__)
    db.table("record_file_media").upsert({
        "file_id": row["id"], "phone_number_id": phone_number_id, "media_id": media_id,
        "uploaded_at": now.isoformat(), "expires_at": (now + MEDIA_REUSE).isoformat(),
    }, on_conflict="file_id,phone_number_id").execute()
    return media_id


def targets(db, tenant_id: str, lead_id: str) -> dict:
    """What a file can be attached to for this customer: their orders and bookings, newest first."""
    from app.services.booking_messages import booking_code, when_text
    from app.services.deals import order_code
    deals = (db.table("deals").select("id,deal_number,order_code,created_at").eq("tenant_id", tenant_id)
             .eq("lead_id", lead_id).order("created_at", desc=True).limit(30).execute()).data or []
    books = (db.table("bookings").select("id,number,start_at,status").eq("tenant_id", tenant_id)
             .eq("lead_id", lead_id).order("start_at", desc=True).limit(30).execute()).data or []
    return {
        "deals": [{"id": d["id"], "label": f"Order {order_code(d)}"} for d in deals],
        "bookings": [{"id": b["id"], "label": f"Booking {booking_code(b.get('number'))}"
                      + (f" · {when_text(b['start_at'])}" if b.get("start_at") else "")} for b in books],
    }
