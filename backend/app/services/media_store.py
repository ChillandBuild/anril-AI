"""Our own copy of every file in a chat (migrations 353 + 368, private bucket chat-media).

WhatsApp keeps received media only about a week and a chat message stores just "meta:<media id>";
Instagram and Facebook attachment links are short-lived CDN URLs, stored as "store:<key>". So each
file is saved here when it arrives and the chat reads this copy first.
Paths: voice/<tenant_id>/<key> for audio (the layout since 353, so older voice notes still play) and
media/<tenant_id>/<key> for everything else; a business can only ever reach its own.
Every call is best effort: a storage problem never stops a message, a reply or a transcript.
save / load are blocking (up to 50 MB through the sync Supabase client): from async code, run them
with asyncio.to_thread, as keep_from_meta / keep_from_url do.
"""
import asyncio
import hashlib
import logging
import re

import httpx

logger = logging.getLogger(__name__)

BUCKET = "chat-media"
MAX_BYTES = 50 * 1024 * 1024  # the bucket's file_size_limit (368)
# httpx's timeout is per read, so a server trickling bytes never trips it (WhatsApp's file server
# sent a 6.6 MB PDF at ~2 KB/s, 4 Dec): every download also gets this overall limit.
META_DEADLINE_SECONDS = 300
_KEY = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=30.0, follow_redirects=True)


def store_key(message_id: str, index: int = 0) -> str:
    """A safe, stable key for an Instagram / Facebook attachment: their message ids are long and
    contain characters the path check refuses."""
    return hashlib.sha256(f"{message_id}:{index}".encode()).hexdigest()[:40]


def _path(tenant_id: str, key: str, media_type: str) -> str | None:
    if not tenant_id or not _KEY.match(key or "") or not _KEY.match(str(tenant_id)):
        return None
    return f"{'voice' if media_type == 'audio' else 'media'}/{tenant_id}/{key}"


def _mime(mime_type: str | None) -> str:
    return (mime_type or "").split(";")[0].strip().lower() or "application/octet-stream"


def save(db, tenant_id: str, key: str, data: bytes, mime_type: str | None, media_type: str) -> bool:
    """Keep a copy. False (and a log line) when it couldn't be kept."""
    path = _path(tenant_id, key, media_type)
    if not path or not data or len(data) > MAX_BYTES:
        return False
    try:
        db.storage.from_(BUCKET).upload(path, data, {"content-type": _mime(mime_type), "upsert": "true"})
        return True
    except Exception as e:
        logger.warning("Chat file copy not saved tenant=%s key=%s: %s", tenant_id, key, type(e).__name__)
        return False


def load(db, tenant_id: str, key: str, media_type: str) -> bytes | None:
    """The kept copy, or None when there is none (older files, or a save that failed)."""
    path = _path(tenant_id, key, media_type)
    if not path:
        return None
    try:
        data = db.storage.from_(BUCKET).download(path)
        return bytes(data) if isinstance(data, (bytes, bytearray)) and data else None
    except Exception:
        return None


async def keep_from_meta(db, tenant_id: str, media_id: str, media_type: str) -> tuple[bytes, str] | None:
    """Download a WhatsApp file and keep it. (bytes, mime), or None when WhatsApp didn't give it."""
    from app.services.meta_cloud import download_media_from_meta
    try:
        data, mime, _ = await asyncio.wait_for(
            download_media_from_meta(media_id, tenant_id=tenant_id, max_bytes=MAX_BYTES), META_DEADLINE_SECONDS)
    except Exception as e:
        logger.warning("WhatsApp file %s not downloaded for tenant %s: %s", media_id, tenant_id, type(e).__name__)
        return None
    if not data:
        return None
    await asyncio.to_thread(save, db, tenant_id, media_id, data, mime, media_type)
    return data, _mime(mime)


async def keep_from_url(db, tenant_id: str, url: str, key: str, media_type: str) -> tuple[bytes, str] | None:
    """Download an Instagram / Facebook attachment (https only, at most MAX_BYTES) and keep it."""
    if not (url or "").lower().startswith("https://"):
        return None
    try:
        got = await asyncio.wait_for(_download_url(url, tenant_id), META_DEADLINE_SECONDS)
    except Exception as e:
        logger.warning("Attachment download failed for tenant %s: %s", tenant_id, type(e).__name__)
        return None
    if not got:
        return None
    data, mime = got
    await asyncio.to_thread(save, db, tenant_id, key, data, mime, media_type)
    return data, mime


async def _download_url(url: str, tenant_id: str) -> tuple[bytes, str] | None:
    async with _client() as client:
        async with client.stream("GET", url) as resp:
            if resp.url.scheme != "https":
                logger.warning("Attachment redirected off https for tenant %s, not kept", tenant_id)
                return None
            if resp.status_code != 200:
                logger.warning("Attachment download got %s for tenant %s", resp.status_code, tenant_id)
                return None
            chunks, size = [], 0
            async for chunk in resp.aiter_bytes():
                size += len(chunk)
                if size > MAX_BYTES:
                    logger.info("Attachment over %s bytes not kept for tenant %s", MAX_BYTES, tenant_id)
                    return None
                chunks.append(chunk)
            data = b"".join(chunks)
            return (data, _mime(resp.headers.get("content-type"))) if data else None
