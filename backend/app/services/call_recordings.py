"""Call recordings: a PRIVATE bucket, played through short-lived signed links.

call_logs.recording_url holds the object's path in the `call-recordings` bucket
("<call_log_id>.wav"). Rows saved before 2026-12-03 hold the old public link instead;
recording_path() reads both. Nothing sends that stored value to a browser: every API
response goes through sign_recordings(), which swaps it for a link that dies after
4 hours. The route that calls it has already checked the login and the tenant, so only
people who can see the call can play it. tests/test_call_recordings.py fails if a
route returns recording_url without signing it.

Any future recording (Bulk Calls, ...) follows the same rule: store the path, sign on read.

Deleting a call row never removes its file by itself (lead cascades, operator clears, dashboard
deletes, a late upload). Delete call and Clear Data call remove_recordings() at once; the nightly
sweep_orphan_recordings() job removes every file left with no call row.
"""
import logging
import re
import time
from datetime import datetime, timedelta, timezone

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


def remove_recordings(db, stored_values) -> int:
    """Delete the files behind these stored recording_url values, after their rows are gone.
    Never raises: a delete that already happened must not fail over its file. A file left
    behind is removed by the nightly sweep."""
    paths = sorted({p for v in stored_values if (p := recording_path(v))})
    if not paths:
        return 0
    try:
        db.storage.from_(BUCKET).remove(paths)
    except Exception as e:
        logger.warning(f"Could not remove {len(paths)} call recordings (the nightly sweep will): {type(e).__name__}: {e}")
        return 0
    return len(paths)


# "<call_log_id>.<ext>" is the only name the pipeline writes; anything else is never touched.
_RECORDING_NAME = re.compile(r"^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.[a-z0-9]+$")
SWEEP_MIN_AGE = timedelta(hours=24)  # a file this new may belong to an upload still writing its row
SWEEP_BRAKE_MIN = 20  # brake only when many files look orphaned...
_SWEEP_PAGE = 100


def _created(obj: dict) -> datetime | None:
    try:
        created = datetime.fromisoformat(str(obj.get("created_at")).replace("Z", "+00:00"))
    except ValueError:
        return None
    return created if created.tzinfo else created.replace(tzinfo=timezone.utc)


def sweep_orphan_recordings(db, now: datetime | None = None) -> int:
    """Nightly job: remove every recording over a day old whose call_logs row is gone.
    Returns how many files were removed. A failed lookup raises before anything is deleted."""
    cutoff = (now or datetime.now(timezone.utc)) - SWEEP_MIN_AGE
    bucket = db.storage.from_(BUCKET)
    total, candidates, offset = 0, {}, 0  # candidates: call id -> file name
    while True:
        page = bucket.list(None, {"limit": _SWEEP_PAGE, "offset": offset, "sortBy": {"column": "name", "order": "asc"}})
        for obj in page:
            total += 1
            match = _RECORDING_NAME.match(obj.get("name") or "")
            created = _created(obj)
            if match and created and created < cutoff:
                candidates[match.group(1)] = obj["name"]
        if len(page) < _SWEEP_PAGE:
            break
        offset += _SWEEP_PAGE

    ids, existing = sorted(candidates), set()
    for i in range(0, len(ids), _SWEEP_PAGE):
        rows = db.table("call_logs").select("id").in_("id", ids[i:i + _SWEEP_PAGE]).execute().data or []
        existing.update(str(r["id"]) for r in rows)
    orphans = [candidates[i] for i in ids if i not in existing]

    # ...and they are over half the bucket: the signature of a broken row lookup, not of real deletes.
    if len(orphans) >= SWEEP_BRAKE_MIN and len(orphans) * 2 > total:
        logger.error(f"Recording sweep skipped: {len(orphans)} of {total} files look orphaned, too many to trust")
        return 0
    for i in range(0, len(orphans), _SWEEP_PAGE):
        bucket.remove(orphans[i:i + _SWEEP_PAGE])
    if orphans:
        logger.info(f"Recording sweep removed {len(orphans)} orphan files of {total}")
    return len(orphans)
