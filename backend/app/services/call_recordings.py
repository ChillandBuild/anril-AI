"""Call recordings: a PRIVATE bucket, played through short-lived signed links.

call_logs.recording_url holds the object's path in the `call-recordings` bucket
("<call_log_id>.wav"). Rows saved before 2026-12-03 hold the old public link instead;
recording_path() reads both. Nothing sends that stored value to a browser: every API
response goes through sign_recordings(), which swaps it for a link that dies after
4 hours. The route that calls it has already checked the login and the tenant, so only
people who can see the call can play it. tests/test_call_recordings.py fails if a
route returns recording_url without signing it.

Any future recording (Bulk Calls, ...) follows the same rule: store the path, sign on read.
"""
import logging
import time

logger = logging.getLogger(__name__)

BUCKET = "call-recordings"
SIGNED_LINK_SECONDS = 4 * 60 * 60  # long enough for a review session; a page open longer needs a reload to seek
_PUBLIC_MARKER = f"/storage/v1/object/public/{BUCKET}/"

# A link is reused while it has at least an hour left. Pages that poll (RecentCallsTab every
# 10 s) must get the SAME link back: a new <audio src> restarts a recording mid-listen.
# Keyed by path; a path is only reached through a row the route already read under the
# caller's tenant, so a cached link never crosses tenants. One process on Render, so one cache.
_REUSE_WHILE_LEFT = 60 * 60
_CACHE_MAX = 5_000
_signed_cache: dict[str, tuple[str, float]] = {}  # path -> (link, monotonic time it expires)


def recording_path(stored: str | None) -> str | None:
    """The bucket path in a stored value: a bare path, or an old public link to this bucket.
    A link to anywhere else gives None, so it is never fetched or handed out."""
    if not stored:
        return None
    if "://" not in stored:
        return stored
    if _PUBLIC_MARKER in stored:
        return stored.split(_PUBLIC_MARKER, 1)[1].split("?", 1)[0] or None
    return None


def sign_recordings(db, rows: list[dict]) -> list[dict]:
    """Replace each row's recording_url with a 4-hour signed link (one storage call for
    the whole list). A recording that can't be signed comes back as None, so the player
    shows "No recording" instead of the list failing."""
    now = time.monotonic()
    paths = sorted({p for r in rows if (p := recording_path(r.get("recording_url")))})
    signed = {p: hit[0] for p in paths if (hit := _signed_cache.get(p)) and hit[1] - now >= _REUSE_WHILE_LEFT}
    missing = [p for p in paths if p not in signed]
    if missing:
        try:
            for item in db.storage.from_(BUCKET).create_signed_urls(missing, SIGNED_LINK_SECONDS):
                url = item.get("signedURL") or item.get("signedUrl")
                if item.get("path") and url and not item.get("error"):
                    signed[item["path"]] = url
                    _signed_cache[item["path"]] = (url, now + SIGNED_LINK_SECONDS)
        except Exception as e:  # storage down: hide the players, keep the list
            logger.warning(f"Could not sign {len(missing)} call recordings: {type(e).__name__}: {e}")
        if len(_signed_cache) > _CACHE_MAX:
            for p in [p for p, (_, expires) in _signed_cache.items() if expires - now < _REUSE_WHILE_LEFT]:
                del _signed_cache[p]
            if len(_signed_cache) > _CACHE_MAX:
                _signed_cache.clear()
    for r in rows:
        if "recording_url" in r:
            r["recording_url"] = signed.get(recording_path(r["recording_url"]) or "")
    return rows


def download_recording(db, stored: str) -> bytes:
    """The stored recording's bytes, read with the service key (the AI pipeline's retry)."""
    path = recording_path(stored)
    if not path:
        raise RuntimeError("the call's recording is not in the call-recordings bucket")
    return db.storage.from_(BUCKET).download(path)
