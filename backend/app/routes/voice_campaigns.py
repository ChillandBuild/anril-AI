"""Bulk Calls (Call IQ > Bulk Calls): the screens the client's browser calls. Mounted at /api/v1/voice-campaigns.

Example: AstroTamil opens the tab, uploads one recording, picks the saved group "Chennai buyers" (126 people)
and asks for a preview: 8 are skipped (5 asked not to be called, 3 numbers are not real phone numbers), so 118
will be phoned, about 22 minutes. They name it "New year offer" and press Create: one 'draft' campaign plus 118
'queued' call rows. Press Start and it becomes 'running'; the dispatcher (services/voice_campaign_dispatcher.py)
then phones 4 people at a time and Piopiy's reports (routes/voice_campaign_hooks.py) fill in each result.

Who is never called: a lead whose call_status is 'dnc' (asked not to be called), a lead with opted_out = true
(said stop on WhatsApp), and a lead that was deleted is simply not matched. Every query filters tenant_id and the
tenant always comes from the sign-in, never from the request body.
"""
from __future__ import annotations

import io
import logging
import math
import re
import uuid
import wave
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field

from app.config import settings
from app.db.supabase import get_supabase
from app.dependencies.tenant import require_permission
from app.services import reach_audience
from app.services.voice_campaign_connect import count_ready_telecallers
from app.services.voice_campaign_common import (
    AUDIO_BUCKET, CALLS, CAMPAIGNS, CANCELLED, CONNECT_ANSWERED, CONNECT_MISSED, CONNECT_NONE_FREE, DIALING, DONE,
    DRAFT, INTERESTED, NO_ANSWER, NOT_INTERESTED, ON_CALLBACK, ON_CONNECT, QUEUED, RUNNING, STOPPED, estimate_minutes, get_bulk_calls_config, is_blocked, normalize_phone, phone_forms,
)

logger = logging.getLogger(__name__)

# Bulk Calls sits under Call IQ with its own Roles switch, not Reach's: it dials on Anril's paid Piopiy
# account, so no built-in staff role gets it until the owner ticks it. Manage implies view (_has_permission).
require_manage = require_permission("bulk_calls.manage")
require_view = require_permission("bulk_calls.view")

router = APIRouter()

MAX_AUDIO_BYTES = 5 * 1024 * 1024
MAX_AUDIO_SECONDS = 120
MAX_PEOPLE = 5000
INSERT_CHUNK = 500
PAGE = 1000
RESULTS = (INTERESTED, NOT_INTERESTED, NO_ANSWER)
_AUDIO_TYPES = {
    "wav": {"audio/wav", "audio/x-wav", "audio/wave", "audio/vnd.wave"},
    "mp3": {"audio/mpeg", "audio/mp3"},
}
_AUDIO_FILE_RE = re.compile(r"^[0-9a-f]{32}\.(wav|mp3)$")


class Contact(BaseModel):
    phone: str = Field(max_length=40)
    name: str | None = Field(default=None, max_length=200)


class AudienceIn(BaseModel):
    group_id: str | None = None
    contacts: list[Contact] | None = Field(default=None, max_length=50000)


class CampaignIn(AudienceIn):
    name: str = Field(min_length=1, max_length=120)
    audio_url: str = Field(max_length=1000)
    audio_seconds: int | None = Field(default=None, ge=1, le=600)
    on_interested: Literal["callback", "connect"] = ON_CALLBACK  # what a press of 1 does


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _bad(detail: str, code: int = 400) -> HTTPException:
    return HTTPException(status_code=code, detail=detail)


def _uuid_or_404(value: str, what: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        raise _bad(f"{what} not found.", 404)


def _require_enabled(tenant_id: str):
    """The client's Bulk Calls switch. Returns the config; 403 with a plain message when it is off."""
    config = get_bulk_calls_config(tenant_id)
    if not config.enabled or not config.caller_id:
        raise _bad("Bulk Calls is not switched on for your account yet. Please ask the Anril team to turn it on.", 403)
    return config


def _audio_prefix(db, tenant_id: str) -> str:
    """This client's own folder in the public recordings bucket, as a full web address ending in '/'."""
    url = db.storage.from_(AUDIO_BUCKET).get_public_url(f"{tenant_id}/")
    return url.split("?")[0].rstrip("/") + "/"


def _check_audio_url(db, tenant_id: str, audio_url: str) -> None:
    prefix = _audio_prefix(db, tenant_id)
    file_part = audio_url[len(prefix):] if audio_url.startswith(prefix) else ""
    if not _AUDIO_FILE_RE.fullmatch(file_part):  # fullmatch: '$' alone would let a trailing newline through
        raise _bad("That recording was not uploaded from your account. Please upload it again.")


# ── who gets called ───────────────────────────────────────────────────────────

class _Audience(BaseModel):
    people: list[dict]
    skipped_do_not_call: int = 0
    skipped_invalid: int = 0


def _paged(build) -> list[dict]:
    """Every row of a query, paged through the 1000-row cap. `build` returns a fresh query."""
    rows: list[dict] = []
    while True:
        page = build().order("id").range(len(rows), len(rows) + PAGE - 1).execute().data or []
        rows.extend(page)
        if len(page) < PAGE:
            return rows


def _lookup_leads(db, tenant_id: str, phones: list[str]) -> dict[str, dict]:
    """digits phone -> this client's lead with that number (a blocked lead wins over a twin).
    A deleted lead is kept ONLY when it is blocked: deleting a lead does not un-say "do not call me"."""
    found: dict[str, dict] = {}
    for i in range(0, len(phones), 100):
        forms = [f for p in phones[i:i + 100] for f in phone_forms(p)]
        rows = _paged(lambda forms=forms: db.table("leads").select("id,phone,name,do_not_call,opted_out,call_status,deleted_at")
                      .eq("tenant_id", tenant_id).in_("phone", forms))
        for row in rows:
            key = normalize_phone(row.get("phone") or "")
            if not key or (row.get("deleted_at") and not is_blocked(row)):
                continue
            if key not in found or (is_blocked(row) and not is_blocked(found[key])):
                found[key] = row
    return found


def _group_people(db, ctx: dict, group_id: str) -> tuple[list[dict], int]:
    """(people of a saved group, how many of its members already said stop). 404 for a group that is not theirs."""
    gid = _uuid_or_404(group_id, "That group")
    try:
        res = reach_audience.resolve_group(db, ctx, gid)
    except reach_audience.GroupNotFound:
        raise _bad("That group was not found.", 404)
    people = [{"phone": p.get("phone") or "", "name": p.get("name"), "lead_id": p.get("lead_id")}
              for p in res.get("people") or []]
    return people, int(res.get("stopped") or 0)


def _filter_people(db, tenant_id: str, raw: list[dict], already_stopped: int = 0) -> _Audience:
    """Clean phones, drop repeats, match to leads, drop do-not-call. Each raw item: {phone, name?, lead_id?}."""
    unique: dict[str, dict] = {}
    invalid = 0
    for item in raw:
        key = normalize_phone(str(item.get("phone") or ""))
        if key is None:
            invalid += 1
        elif key not in unique:
            unique[key] = item
    if len(unique) > MAX_PEOPLE:
        raise _bad(f"That is {len(unique):,} people. One campaign can have at most {MAX_PEOPLE:,}. Please split it.")
    leads = _lookup_leads(db, tenant_id, list(unique))
    people: list[dict] = []
    blocked = already_stopped
    for key, item in unique.items():
        lead = leads.get(key) or {}
        if is_blocked(lead):
            blocked += 1
            continue
        people.append({"phone": key, "name": (item.get("name") or lead.get("name") or None),
                       "lead_id": lead.get("id") or item.get("lead_id")})
    return _Audience(people=people, skipped_do_not_call=blocked, skipped_invalid=invalid)


def _build_audience(db, ctx: dict, body: AudienceIn) -> _Audience:
    """The shared builder behind preview and create: exactly one of group_id / contacts."""
    if bool(body.group_id) == (body.contacts is not None):
        raise _bad("Choose a saved group or add phone numbers, not both and not neither.")
    if body.group_id:
        raw, stopped = _group_people(db, ctx, body.group_id)
    else:
        raw, stopped = [c.model_dump() for c in body.contacts or []], 0
    return _filter_people(db, ctx["tenant_id"], raw, stopped)


def _stats(audience: _Audience) -> dict:
    return {"total": len(audience.people), "skipped_do_not_call": audience.skipped_do_not_call,
            "skipped_invalid": audience.skipped_invalid,
            "estimate_minutes": estimate_minutes(len(audience.people), settings.piopiy_max_concurrent)}


# ── the recording ─────────────────────────────────────────────────────────────

def _wav_seconds(content: bytes) -> float:
    """Length of a WAV file. 400 when it is not a readable WAV (a text file renamed to .wav, say)."""
    try:
        with wave.open(io.BytesIO(content)) as w:
            rate, frames = w.getframerate(), w.getnframes()
    except (wave.Error, EOFError):
        raise _bad("That file is not a readable .wav recording. Please export it again and upload it.")
    if rate <= 0 or frames <= 0:
        raise _bad("That recording has no sound in it.")
    return frames / rate


def _looks_like_mp3(content: bytes) -> bool:
    """An MP3 starts with an 'ID3' tag or with a sound frame (11 set bits). A renamed text file has neither."""
    return content[:3] == b"ID3" or (len(content) > 1 and content[0] == 0xFF and content[1] & 0xE0 == 0xE0)


def _store_audio(db, path: str, content: bytes, content_type: str) -> str:
    """Save to the public recordings bucket (Piopiy fetches it by plain https) and return its public address."""
    try:
        bucket = db.storage.from_(AUDIO_BUCKET)
        bucket.upload(path, content, {"content-type": content_type})
        return bucket.get_public_url(path).split("?")[0]
    except Exception:
        logger.exception("voice campaign audio upload failed")
        raise _bad("We could not save your recording. Please try again in a minute.", 502)


@router.get("/config")
def get_config(ctx: dict = Depends(require_view)):
    config = get_bulk_calls_config(ctx["tenant_id"])
    try:
        telecallers = count_ready_telecallers(get_supabase(), ctx["tenant_id"])
    except Exception:  # the tab must still load; the screen just shows no telecaller hint
        logger.warning("bulk calls: counting ready telecallers failed for tenant %s", ctx["tenant_id"], exc_info=True)
        telecallers = {"with_mobile": 0, "free_now": 0, "free_names": []}
    return {"enabled": config.enabled, "caller_id": config.caller_id if config.enabled else None,
            "at_a_time": settings.piopiy_max_concurrent, "calling_hours": "9 am to 9 pm", "telecallers": telecallers}


@router.get("/groups")
def list_call_groups(ctx: dict = Depends(require_view)):
    """Saved groups for the picker, for someone who may have Bulk Calls but not Leads (the full list needs
    leads.view). Names and sizes only: no rules, makers, spend or where each group is used. Must stay above
    "/{campaign_id}" or "groups" would be read as a campaign id."""
    from app.routes.customer_groups import list_groups  # the one place group sizes are worked out
    return [{"id": g["id"], "name": g["name"], "member_count": g.get("member_count", 0)} for g in list_groups(ctx)]


@router.post("/audio")
async def upload_audio(file: UploadFile = File(...), ctx: dict = Depends(require_manage)):
    tenant_id = ctx["tenant_id"]
    _require_enabled(tenant_id)  # the bucket is public and shared: only clients with Bulk Calls on may fill it
    file_name = (file.filename or "recording").strip()[:120] or "recording"
    ext = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    if ext not in _AUDIO_TYPES:
        raise _bad("Please upload a .wav or .mp3 recording.")
    content_type = (file.content_type or "").split(";")[0].strip().lower()
    if content_type not in _AUDIO_TYPES[ext]:
        raise _bad(f"That file does not look like a .{ext} recording. Please upload a .wav or .mp3 file.")
    content = await file.read(MAX_AUDIO_BYTES + 1)
    if not content:
        raise _bad("That file is empty. Please choose your recording again.")
    if len(content) > MAX_AUDIO_BYTES:
        raise _bad("That recording is bigger than 5 MB. Please upload a shorter or smaller file.")
    seconds: int | None = None
    if ext == "wav":
        length = _wav_seconds(content)
        if length > MAX_AUDIO_SECONDS:
            raise _bad(f"That recording is {math.ceil(length)} seconds long. The longest allowed is {MAX_AUDIO_SECONDS} seconds.")
        seconds = max(1, math.ceil(length))
    elif not _looks_like_mp3(content):
        raise _bad("That file is not a readable .mp3 recording. Please export it again and upload it.")
    url = _store_audio(get_supabase(), f"{tenant_id}/{uuid.uuid4().hex}.{ext}", content, content_type)
    return {"audio_url": url, "audio_seconds": seconds, "file_name": file_name}


# ── preview and create ────────────────────────────────────────────────────────

@router.post("/preview")
def preview_audience(body: AudienceIn, ctx: dict = Depends(require_view)):
    return _stats(_build_audience(get_supabase(), ctx, body))


def _insert_calls(db, tenant_id: str, campaign_id: str, people: list[dict]) -> None:
    rows = [{"campaign_id": campaign_id, "tenant_id": tenant_id, "lead_id": p["lead_id"], "phone": p["phone"],
             "name": p["name"], "status": QUEUED} for p in people]
    for i in range(0, len(rows), INSERT_CHUNK):
        db.table(CALLS).insert(rows[i:i + INSERT_CHUNK]).execute()


def _require_telecaller_for_connect(db, tenant_id: str, on_interested: str) -> None:
    """Live connect needs someone to ring. Example: AstroTamil picks "connect" but no telecaller has a mobile
    saved (Lakshmi has none) -> 400 now, instead of every pressed 1 silently falling back to the call-back list."""
    if on_interested == ON_CONNECT and not count_ready_telecallers(db, tenant_id).get("with_mobile"):
        raise _bad("Add a mobile number for at least one telecaller to use live connect.")


def _create_draft(db, ctx: dict, name: str, audio_url: str, audio_seconds: int | None,
                  audience: _Audience, caller_id: str, on_interested: str = ON_CALLBACK) -> dict:
    """One 'draft' campaign plus one 'queued' call row per person. Zero people = 400."""
    if not audience.people:
        raise _bad("Nobody is left to call. Everyone was skipped (do-not-call or not a real phone number).")
    tenant_id = ctx["tenant_id"]
    row = {"tenant_id": tenant_id, "name": name, "audio_url": audio_url, "audio_seconds": audio_seconds,
           "caller_id": caller_id, "status": DRAFT, "total_count": len(audience.people),
           "on_interested": on_interested}
    if ctx.get("user_id"):
        row["created_by"] = ctx["user_id"]
    campaign_id = db.table(CAMPAIGNS).insert(row).execute().data[0]["id"]
    try:
        _insert_calls(db, tenant_id, campaign_id, audience.people)
    except Exception:
        logger.exception("voice campaign %s: saving the people failed, removing the empty draft", campaign_id)
        db.table(CAMPAIGNS).delete().eq("id", campaign_id).eq("tenant_id", tenant_id).execute()
        raise _bad("We could not save the list of people. Nothing was created. Please try again.", 500)
    logger.info("voice campaign %s created for tenant %s: %d people", campaign_id, tenant_id, len(audience.people))
    return {"id": campaign_id, **{k: v for k, v in _stats(audience).items() if k != "total"},
            "total_count": len(audience.people)}


@router.post("/")
def create_campaign(body: CampaignIn, ctx: dict = Depends(require_manage)):
    tenant_id = ctx["tenant_id"]
    config = _require_enabled(tenant_id)
    name = body.name.strip()
    if not name:
        raise _bad("Please give the campaign a name.")
    db = get_supabase()
    _check_audio_url(db, tenant_id, body.audio_url)
    audience = _build_audience(db, ctx, body)
    _require_telecaller_for_connect(db, tenant_id, body.on_interested)
    return _create_draft(db, ctx, name, body.audio_url, body.audio_seconds, audience, config.caller_id,
                         body.on_interested)


# ── one campaign: read, start, stop, call again ───────────────────────────────

_SUMMARY_COLUMNS = ("id,name,status,stop_reason,total_count,audio_seconds,caller_id,created_at,started_at,finished_at,"
                    "on_interested")
_COUNT_KEYS = (QUEUED, DIALING, INTERESTED, NOT_INTERESTED, NO_ANSWER, CANCELLED, "talked_live", "connect_missed")


def _get_campaign(db, tenant_id: str, campaign_id: str, columns: str = _SUMMARY_COLUMNS) -> dict:
    cid = _uuid_or_404(campaign_id, "That campaign")
    rows = (db.table(CAMPAIGNS).select(columns).eq("id", cid).eq("tenant_id", tenant_id).limit(1).execute().data or [])
    if not rows:
        raise _bad("That campaign was not found.", 404)
    return rows[0]


def _counts(db, tenant_id: str, campaign_ids: list[str]) -> dict[str, dict[str, int]]:
    """campaign id -> {queued, dialing, interested, not_interested, no_answer, cancelled, talked_live, connect_missed}.
    Example: AstroTamil's "New year offer": 9 pressed 1, 6 talked to Lakshmi (talked_live), 3 got nobody (connect_missed)."""
    out = {cid: dict.fromkeys(_COUNT_KEYS, 0) for cid in campaign_ids}
    if not campaign_ids:
        return out
    # Counted in the database (migration 357): one small answer instead of every call row.
    rows = db.rpc("voice_campaign_counts", {"p_tenant_id": tenant_id, "p_campaign_ids": campaign_ids}).execute().data
    for r in rows or []:
        bucket = out.get(r.get("campaign_id"))
        if bucket is None:
            continue
        people = int(r.get("people") or 0)
        if r.get("status") in (QUEUED, DIALING, CANCELLED):
            bucket[r["status"]] += people
        if r.get("result") in RESULTS:
            bucket[r["result"]] += people
    # Live-connect outcomes (migration 360): one extra answer per request. A failure must not break the page.
    try:
        connect = db.rpc("voice_campaign_connect_counts",
                         {"p_tenant_id": tenant_id, "p_campaign_ids": campaign_ids}).execute().data
    except Exception:
        logger.warning("bulk calls: live-connect counts failed for tenant %s, showing zeros", tenant_id, exc_info=True)
        connect = []
    for r in connect or []:
        bucket = out.get(r.get("campaign_id"))
        if bucket is None:
            continue
        people = int(r.get("people") or 0)
        if r.get("connect_status") == CONNECT_ANSWERED:
            bucket["talked_live"] += people
        elif r.get("connect_status") in (CONNECT_MISSED, CONNECT_NONE_FREE):
            bucket["connect_missed"] += people
    return out


def _summary(row: dict, counts: dict[str, int]) -> dict:
    keys = _SUMMARY_COLUMNS.split(",")
    return {**{k: row.get(k) for k in keys}, "on_interested": row.get("on_interested") or ON_CALLBACK,
            "counts": counts}


async def _kick_dispatcher() -> None:
    """Start the first calls now. Runs after the reply is sent, so a slow Piopiy never hangs the
    Start button; if it fails, the every-minute scheduler job picks the campaign up anyway."""
    try:
        from app.services import voice_campaign_dispatcher
        await voice_campaign_dispatcher.dispatch_once()
    except Exception:
        logger.exception("bulk calls: first dispatch failed (the scheduler retries within a minute)")


@router.post("/{campaign_id}/start")
def start_campaign(campaign_id: str, background_tasks: BackgroundTasks, ctx: dict = Depends(require_manage)):
    tenant_id = ctx["tenant_id"]
    db = get_supabase()
    row = _get_campaign(db, tenant_id, campaign_id)
    if row["status"] != DRAFT:
        raise _bad("This campaign was already started or stopped.", 409)
    _require_enabled(tenant_id)
    won = (db.table(CAMPAIGNS).update({"status": RUNNING, "started_at": _now()})
           .eq("id", row["id"]).eq("tenant_id", tenant_id).eq("status", DRAFT).execute().data)
    if not won:
        raise _bad("This campaign was already started or stopped.", 409)
    background_tasks.add_task(_kick_dispatcher)
    return {"id": row["id"], "status": RUNNING}


@router.post("/{campaign_id}/stop")
def stop_campaign(campaign_id: str, ctx: dict = Depends(require_manage)):
    tenant_id = ctx["tenant_id"]
    db = get_supabase()
    row = _get_campaign(db, tenant_id, campaign_id)
    if row["status"] not in (RUNNING, DRAFT):
        raise _bad("This campaign is already finished or stopped.", 409)
    won = (db.table(CAMPAIGNS).update({"status": STOPPED, "stop_reason": "client", "finished_at": _now()})
           .eq("id", row["id"]).eq("tenant_id", tenant_id).in_("status", [RUNNING, DRAFT]).execute().data)
    if not won:
        raise _bad("This campaign is already finished or stopped.", 409)
    # People still waiting are cancelled; calls already ringing finish on their own.
    (db.table(CALLS).update({"status": CANCELLED}).eq("campaign_id", row["id"])
     .eq("tenant_id", tenant_id).eq("status", QUEUED).execute())
    return {"id": row["id"], "status": STOPPED}


@router.get("/")
def list_campaigns(ctx: dict = Depends(require_view)):
    tenant_id = ctx["tenant_id"]
    db = get_supabase()
    rows = (db.table(CAMPAIGNS).select(_SUMMARY_COLUMNS).eq("tenant_id", tenant_id)
            .order("created_at", desc=True).limit(50).execute().data or [])
    counts = _counts(db, tenant_id, [r["id"] for r in rows])
    return {"campaigns": [_summary(r, counts[r["id"]]) for r in rows]}


def _telecaller_names(db, tenant_id: str, ids: set[str]) -> dict[str, str]:
    """telecaller id -> name for one page of calls, in ONE query (none at all when nobody was connected).
    Example: the page has 3 people Lakshmi talked to -> {"<Lakshmi's id>": "Lakshmi"}."""
    if not ids:
        return {}
    found = db.table("callers").select("id,name").eq("tenant_id", tenant_id).in_("id", list(ids)).execute().data or []
    return {r["id"]: r.get("name") for r in found}


@router.get("/{campaign_id}")
def get_campaign(campaign_id: str, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                 result: str | None = None, ctx: dict = Depends(require_view)):
    tenant_id = ctx["tenant_id"]
    if result is not None and result not in RESULTS:
        raise _bad("result must be one of: interested, not_interested, no_answer.")
    db = get_supabase()
    row = _get_campaign(db, tenant_id, campaign_id)
    query = (db.table(CALLS).select("id,name,phone,status,result,ended_at,connect_status,connect_caller_id", count="exact")
             .eq("campaign_id", row["id"]).eq("tenant_id", tenant_id))
    if result:
        query = query.eq("result", result)
    page = query.order("created_at").order("id").range(offset, offset + limit - 1).execute()
    rows = page.data or []
    names = _telecaller_names(db, tenant_id, {c["connect_caller_id"] for c in rows if c.get("connect_caller_id")})
    calls = [{**{k: c.get(k) for k in ("id", "name", "phone", "status", "result", "ended_at", "connect_status")},
              "connect_caller_name": names.get(c.get("connect_caller_id"))} for c in rows]
    counts = _counts(db, tenant_id, [row["id"]])[row["id"]]
    total = page.count if page.count is not None else len(calls)
    return {"campaign": _summary(row, counts), "calls": calls, "total_calls": total}


@router.post("/{campaign_id}/call-no-answers-again")
def call_no_answers_again(campaign_id: str, ctx: dict = Depends(require_manage)):
    tenant_id = ctx["tenant_id"]
    db = get_supabase()
    old = _get_campaign(db, tenant_id, campaign_id, columns="id,name,status,audio_url,audio_seconds,on_interested")
    if old["status"] not in (DONE, STOPPED):
        raise _bad("You can call the people who did not answer once the campaign has finished or been stopped.", 409)
    config = _require_enabled(tenant_id)
    rows = _paged(lambda: db.table(CALLS).select("id,phone,name,lead_id").eq("tenant_id", tenant_id)
                  .eq("campaign_id", old["id"]).eq("result", NO_ANSWER))
    if not rows:
        raise _bad("Nobody missed this call, so there is no one to call again.")
    audience = _filter_people(db, tenant_id, rows)
    on_interested = old.get("on_interested") or ON_CALLBACK
    # The choice is not shown on this path, so never refuse here. Every telecaller mobile was removed
    # since the first campaign: same as "nobody is free", people who press 1 get a call-back.
    if on_interested == ON_CONNECT and not count_ready_telecallers(db, tenant_id).get("with_mobile"):
        on_interested = ON_CALLBACK
    name = f"{old['name'][:112]} (again)"
    return _create_draft(db, ctx, name, old["audio_url"], old.get("audio_seconds"), audience, config.caller_id,
                         on_interested)
