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
import json
import logging
import math
import re
import uuid
import wave
from datetime import datetime, timedelta, timezone
from typing import Literal, get_args

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field, field_validator

from app.config import settings
from app.config_dynamic import get_setting, invalidate_cache
from app.db.supabase import get_supabase
from app.dependencies.tenant import require_any_permission, require_permission
from app.services import interested_pool, reach_audience
from app.services.call_rules import get_rules
from app.services.voice_ai_meter import campaign_meter
from app.services.voice_campaign_connect import count_ready_telecallers
from app.services.voice_campaign_common import (
    AI_CALLS, AUDIO_BUCKET, BATCHES, CALL_DONE, CALLS, CAMPAIGNS, CANCELLED, CONNECT_ANSWERED,
    CONNECT_MISSED, CONNECT_NONE_FREE, DIALING, DONE, DRAFT, HEALTH, INTERESTED, KEY_CALLBACK,
    KEY_CONNECT, NO_ANSWER, NOT_INTERESTED, ON_CALLBACK, ON_CONNECT, QUEUED, RECORDINGS, RUNNING, SCHEDULED,
    STOPPED, clean_contact_values, clean_key_actions, calling_hours_label, estimate_minutes, get_bulk_calls_config, is_blocked,
    month_start_utc, normalize_phone, phone_forms, within_calling_hours,
)
from app.services.voice_campaign_common import (
    AI_DOWN_PAUSE, AI_DOWN_RECORDING, AI_DOWN_SECOND, AI_DOWN_TELECALLER, AI_MAX_SECONDS_DEFAULT,
    AI_MAX_SECONDS_MAX, AI_MAX_SECONDS_MIN, AI_VOICES, CALL_AI_PROFILE_KEY, CALL_AI_TEXT_FIELDS, HANDOVER_WARM,
    MODE_AI, MODE_RECORDING, ON_AI, TRANSCRIPT_CHOICES, clean_call_ai_profile, get_call_ai_profile,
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
MAX_RECORDINGS = 50          # saved recordings per client (deleted ones do not count)
PAUSED_AFTER = timedelta(minutes=2)   # a blocked dispatcher shorter than this is a blip, not a pause
PAUSED_REASON = "Calls are paused while Anril fixes a setting. They will carry on by themselves."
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
    values: dict[str, str] | None = Field(default=None, max_length=5)  # extra columns from the file: {"city": "Madurai"}


class AudienceIn(BaseModel):
    group_id: str | None = None
    contacts: list[Contact] | None = Field(default=None, max_length=50000)
    # Where the list came from, for the results page's "Added" filter (migration 370). A label only, never
    # used in a query. Example: source "csv", source_name "chennai-dec.csv". Ignored for a group: kind "group".
    source: Literal["csv", "paste"] | None = None
    source_name: str | None = Field(default=None, max_length=120)


class CampaignIn(AudienceIn):
    name: str = Field(min_length=1, max_length=120)
    audio_url: str | None = Field(default=None, max_length=1000)   # a fresh upload ...
    audio_seconds: int | None = Field(default=None, ge=1, le=600)
    recording_id: str | None = Field(default=None, max_length=64)  # ... or a saved recording: exactly one
    on_interested: Literal["callback", "connect", "ai"] = ON_CALLBACK  # what a press of 1 does
    interested_assign: Literal["shared", "auto"] = "shared"  # call-back list: any telecaller takes them, or a free one is given them (migration 365)
    key_actions: dict[str, Literal["connect", "callback", "stop"]] | None = None  # what other keys do
    mode: Literal["recording", "ai"] = MODE_RECORDING  # how the call starts (migration 362)
    ai_settings: "AiSettingsIn | None" = None          # used when the AI starts the call or takes a press of 1


class AiSettingsIn(BaseModel):
    """One campaign's AI choices. Example: goal "Pongal offer: 20% off reports till 15 Jan", interested_rule
    "wants the offer or asks for a call back", handover warm, on_ai_down recording, max_seconds 300."""
    goal: str = Field(default="", max_length=300)
    interested_rule: str = Field(default="", max_length=300)
    handover: Literal["warm", "blind"] = HANDOVER_WARM
    on_ai_down: Literal["pause", "recording", "telecaller", "second_agent"] = AI_DOWN_PAUSE
    max_seconds: int = Field(default=AI_MAX_SECONDS_DEFAULT, ge=AI_MAX_SECONDS_MIN, le=AI_MAX_SECONDS_MAX)


CampaignIn.model_rebuild()


class CallAiIn(BaseModel):
    """The Call AI page. Unknown voice or transcript choice = 422 (never silently swapped for a default)."""
    about: str = Field(default="", max_length=CALL_AI_TEXT_FIELDS["about"])
    products: str = Field(default="", max_length=CALL_AI_TEXT_FIELDS["products"])
    questions: str = Field(default="", max_length=CALL_AI_TEXT_FIELDS["questions"])
    tone: str = Field(default="", max_length=CALL_AI_TEXT_FIELDS["tone"])
    never: str = Field(default="", max_length=CALL_AI_TEXT_FIELDS["never"])
    voice: str = "Kore"
    transcript: str = "summary"

    @field_validator("voice")
    @classmethod
    def _known_voice(cls, value: str) -> str:
        if value not in AI_VOICES:
            raise ValueError("Pick one of the listed voices.")
        return value

    @field_validator("transcript")
    @classmethod
    def _known_transcript(cls, value: str) -> str:
        if value not in TRANSCRIPT_CHOICES:
            raise ValueError("Pick full, summary or none.")
        return value


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _now() -> str:
    return _utcnow().isoformat()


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


AI_OFF = "Anril AI is not switched on for your account yet. Please ask the Anril team to turn it on."


def _has_gemini_key(tenant_id: str) -> bool:
    """The AI runs on the client's own Gemini key (Anril's per-client key rule); without it the AI cannot talk."""
    return bool(get_setting("gemini_api_key", tenant_id=tenant_id))


def _save_tenant_setting(tenant_id: str, key: str, value: str) -> None:
    """Upsert one app_settings row for this client. Unlike save_setting, a failed write is a 502, never silent."""
    try:
        get_supabase().table("app_settings").upsert(
            {"key": key, "value": value, "tenant_id": tenant_id, "is_secret": False}, on_conflict="key,tenant_id",
        ).execute()
    except Exception:
        logger.exception("bulk calls: saving %s failed for tenant %s", key, tenant_id)
        raise _bad("We could not save that. Please try again in a minute.", 502)
    invalidate_cache(key)


def _uses_ai(mode: str, on_interested: str) -> bool:
    return mode == MODE_AI or on_interested == ON_AI


def _checked_ai_settings(db, tenant_id: str, config, mode: str, on_interested: str, raw: "AiSettingsIn | None",
                         has_recording: bool) -> dict | None:
    """The campaign's AI choices, or None when the AI is not used. Each choice is refused here, in a plain
    sentence, when what it needs is missing. Example: on_ai_down "recording" with no recording picked -> 400
    "Pick a recording to play when Anril AI cannot take a call."; Kelir with the AI off -> 403."""
    if not _uses_ai(mode, on_interested):
        return None
    if mode == MODE_AI and on_interested == ON_AI:
        raise _bad("When Anril AI starts the call, a press of 1 cannot go to the AI again. Pick a telecaller or the call-back list.")
    if not config.ai_enabled:
        raise _bad(AI_OFF, 403)
    if not _has_gemini_key(tenant_id):
        raise _bad("Anril AI talks using your own Gemini key. Please add it in Settings first.")
    goal, rule = (raw.goal.strip(), raw.interested_rule.strip()) if raw else ("", "")
    if not goal or not rule:
        raise _bad("Please write Anril AI's goal for this campaign and what counts as interested.")
    ai = raw.model_dump()
    ai.update(goal=goal, interested_rule=rule)
    if mode == MODE_AI:
        down = ai["on_ai_down"]
        if down == AI_DOWN_RECORDING and not has_recording:
            raise _bad("Pick a recording to play when Anril AI cannot take a call.")
        if down == AI_DOWN_TELECALLER and not count_ready_telecallers(db, tenant_id).get("with_mobile"):
            raise _bad("Add a mobile number for at least one telecaller to ring them when Anril AI is down.")
        if down == AI_DOWN_SECOND and not settings.piopiy_ai_second_agent_id:
            raise _bad("The backup Anril AI is not set up yet. Please pick another choice for when the AI is down.")
    return ai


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


ADD_TOO_MANY = "That is {n:,} people. You can add at most {max:,} at a time. Please split it."


def _filter_people(db, tenant_id: str, raw: list[dict], already_stopped: int = 0,
                   too_many: str | None = None) -> _Audience:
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
        if too_many:
            raise _bad(too_many.format(n=len(unique), max=MAX_PEOPLE))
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
                       "lead_id": lead.get("id") or item.get("lead_id"),
                       "values": clean_contact_values(item.get("values"))})
    return _Audience(people=people, skipped_do_not_call=blocked, skipped_invalid=invalid)


def _build_audience(db, ctx: dict, body: AudienceIn, too_many: str | None = None) -> _Audience:
    """The shared builder behind preview and create: exactly one of group_id / contacts."""
    if bool(body.group_id) == (body.contacts is not None):
        raise _bad("Choose a saved group or add phone numbers, not both and not neither.")
    if body.group_id:
        raw, stopped = _group_people(db, ctx, body.group_id)
    else:
        raw, stopped = [c.model_dump() for c in body.contacts or []], 0
    return _filter_people(db, ctx["tenant_id"], raw, stopped, too_many)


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


def _usage(db, tenant_id: str, cap: int) -> dict:
    """The tiles on the page: answered calls and rupees this month, and calls ringing right now.
    Example: AstroTamil, 1-12 Dec: 312 answered of 2000, Rs 127.14, 3 phones ringing.
    A read that fails shows zeros: the tab must still load."""
    out = {"answered_this_month": 0, "monthly_cap": cap, "rupees_this_month": 0.0, "in_flight": 0}
    try:
        rows = db.rpc("voice_campaign_month_usage", {"p_tenant_id": tenant_id,
                                                      "p_since": month_start_utc(datetime.now(timezone.utc))}).execute().data
        row = (rows or [{}])[0]
        out["answered_this_month"] = int(row.get("answered") or 0)
        out["rupees_this_month"] = round(float(row.get("rupees") or 0), 2)
    except Exception:
        logger.warning("bulk calls: this month's usage failed for tenant %s, showing zeros", tenant_id, exc_info=True)
    try:
        res = (db.table(CALLS).select("id", count="exact").eq("tenant_id", tenant_id).eq("status", DIALING)
               .limit(1).execute())
        out["in_flight"] = int(res.count or 0)
    except Exception:
        logger.warning("bulk calls: counting live calls failed for tenant %s", tenant_id, exc_info=True)
    return out


def _is_paused(db) -> bool:
    """True when the dispatcher has been blocked for over 2 minutes (a broken Piopiy setting stops everyone).
    Example: blocked_since 5 minutes ago -> True; 30 seconds ago -> False (a blip). A failed read -> False."""
    try:
        rows = db.table(HEALTH).select("blocked_since").eq("id", 1).limit(1).execute().data or []
        since = (rows[0] if rows else {}).get("blocked_since")
        if not since:
            return False
        started = datetime.fromisoformat(str(since).replace("Z", "+00:00"))
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) - started > PAUSED_AFTER
    except Exception:
        logger.warning("bulk calls: reading the dispatch health failed, showing not paused", exc_info=True)
        return False


@router.get("/config")
def get_config(ctx: dict = Depends(require_view)):
    config = get_bulk_calls_config(ctx["tenant_id"])
    try:
        telecallers = count_ready_telecallers(get_supabase(), ctx["tenant_id"])
    except Exception:  # the tab must still load; the screen just shows no telecaller hint
        logger.warning("bulk calls: counting ready telecallers failed for tenant %s", ctx["tenant_id"], exc_info=True)
        telecallers = {"with_mobile": 0, "free_now": 0, "free_names": []}
    db = get_supabase()
    paused = _is_paused(db)
    return {"enabled": config.enabled, "caller_id": config.caller_id if config.enabled else None,
            "at_a_time": settings.piopiy_max_concurrent, "calling_hours": calling_hours_label(get_rules(db, ctx["tenant_id"])), "telecallers": telecallers,
            "usage": _usage(db, ctx["tenant_id"], config.monthly_answered_cap),
            "paused": paused, "paused_reason": PAUSED_REASON if paused else None,
            "ai": {"enabled": config.ai_enabled, "has_gemini_key": _has_gemini_key(ctx["tenant_id"]),
                   "second_agent": bool(settings.piopiy_ai_second_agent_id),
                   "usage": _ai_usage(db, ctx["tenant_id"], config.ai_monthly_minutes_cap) if config.ai_enabled else None}}


def _ai_usage(db, tenant_id: str, minutes_cap: int) -> dict:
    """The AI tiles: AI calls, minutes (of the monthly cap), estimated provider rupees and line rupees this month.
    Example: AstroTamil, 1-12 Dec: 140 calls, 355 of 600 minutes, Rs 196.40 Gemini (estimated), Rs 136.50 line.
    A read that fails shows zeros: the tab must still load."""
    out = {"calls": 0, "minutes": 0, "minutes_cap": minutes_cap, "provider_rupees": 0.0, "line_rupees": 0.0}
    try:
        rows = db.rpc("voice_ai_month_usage", {"p_tenant_id": tenant_id,
                                                "p_since": month_start_utc(datetime.now(timezone.utc))}).execute().data
        row = (rows or [{}])[0]
        out.update(calls=int(row.get("calls") or 0), minutes=int(row.get("seconds") or 0) // 60,
                   provider_rupees=round(float(row.get("provider_inr") or 0), 2),
                   line_rupees=round(float(row.get("line_inr") or 0), 2))
    except Exception:
        logger.warning("bulk calls: this month's AI usage failed for tenant %s, showing zeros", tenant_id, exc_info=True)
    return out


# ── the Call AI page: the AI's own facts, separate from the WhatsApp setup ─────

def _call_ai_page(tenant_id: str, profile: dict) -> dict:
    return {"profile": profile, "voices": list(AI_VOICES),
            "has_whatsapp_setup": bool((get_setting("business_description", tenant_id=tenant_id) or "").strip()),
            "has_gemini_key": _has_gemini_key(tenant_id)}


@router.get("/call-ai")
def get_call_ai(ctx: dict = Depends(require_view)):
    return _call_ai_page(ctx["tenant_id"], get_call_ai_profile(ctx["tenant_id"]))


@router.put("/call-ai")
def save_call_ai(body: CallAiIn, ctx: dict = Depends(require_manage)):
    profile = clean_call_ai_profile(body.model_dump())
    _save_tenant_setting(ctx["tenant_id"], CALL_AI_PROFILE_KEY, json.dumps(profile, ensure_ascii=False))
    return _call_ai_page(ctx["tenant_id"], profile)


@router.get("/call-ai/from-whatsapp")
def call_ai_from_whatsapp(ctx: dict = Depends(require_view)):
    """A filled-in Call AI page from the client's WhatsApp business profile, NOT saved: the client checks it
    and presses Save. Example: ABOUT US -> about, HOW CUSTOMERS BUY -> products, HOW TO SOUND -> tone,
    WHAT YOU MUST NEVER DO -> never. 404 for a client with no WhatsApp setup (a calls-only client)."""
    from app.services import business_profile
    tenant_id = ctx["tenant_id"]
    description = (get_setting("business_description", tenant_id=tenant_id) or "").strip()
    if not description:
        raise _bad("There is no WhatsApp setup to copy from. Please fill in the page yourself.", 404)
    sections = business_profile.parse(description).sections
    current = get_call_ai_profile(tenant_id)
    filled = {**current, "about": sections.get("about", ""), "products": sections.get("how_to_buy", ""),
              "tone": sections.get("voice", ""), "never": sections.get("never", "")}
    return _call_ai_page(tenant_id, clean_call_ai_profile(filled))


@router.get("/groups")
def list_call_groups(ctx: dict = Depends(require_view)):
    """Saved groups for the picker, for someone who may have Bulk Calls but not Leads (the full list needs
    leads.view). Names and sizes only: no rules, makers, spend or where each group is used. Must stay above
    "/{campaign_id}" or "groups" would be read as a campaign id."""
    from app.routes.customer_groups import list_groups  # the one place group sizes are worked out
    return [{"id": g["id"], "name": g["name"], "member_count": g.get("member_count", 0)} for g in list_groups(ctx)]


async def _check_and_store_audio(file: UploadFile, tenant_id: str) -> tuple[str, int | None, str]:
    """The one set of checks for every recording upload. Returns (public address, seconds or None, file name).
    Example: Lakshmi's "offer.wav", 1 second long -> (".../<tenant>/<random>.wav", 1, "offer.wav")."""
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
    return url, seconds, file_name


@router.post("/audio")
async def upload_audio(file: UploadFile = File(...), ctx: dict = Depends(require_manage)):
    tenant_id = ctx["tenant_id"]
    _require_enabled(tenant_id)  # the bucket is public and shared: only clients with Bulk Calls on may fill it
    url, seconds, file_name = await _check_and_store_audio(file, tenant_id)
    return {"audio_url": url, "audio_seconds": seconds, "file_name": file_name}


# ── the recordings library: upload once, pick in any campaign ─────────────────

_RECORDING_COLUMNS = "id,name,audio_url,audio_seconds,file_name,created_at,callback_greeting"


class RecordingRename(BaseModel):
    name: str = Field(max_length=120)


def _recording_view(row: dict, used_count: int) -> dict:
    return {**{k: row.get(k) for k in _RECORDING_COLUMNS.split(",")}, "callback_greeting": bool(row.get("callback_greeting")),
            "used_count": used_count}


def _used_counts(db, tenant_id: str, recording_ids: list[str]) -> dict[str, int]:
    """recording id -> how many of this client's campaigns use it. Example: "Pongal offer" is in 2 -> {id: 2}."""
    out = dict.fromkeys(recording_ids, 0)
    if not recording_ids:
        return out
    rows = _paged(lambda: db.table(CAMPAIGNS).select("id,recording_id").eq("tenant_id", tenant_id)
                  .in_("recording_id", recording_ids).is_("deleted_at", "null"))
    for r in rows:
        if r.get("recording_id") in out:
            out[r["recording_id"]] += 1
    return out


def _live_recording(db, tenant_id: str, recording_id: str) -> dict:
    """This client's recording that is not deleted. 404 "Recording not found." for anyone else's, a deleted one
    or an id that is not an id."""
    rid = _uuid_or_404(recording_id, "Recording")
    rows = (db.table(RECORDINGS).select(_RECORDING_COLUMNS).eq("id", rid).eq("tenant_id", tenant_id)
            .is_("deleted_at", "null").limit(1).execute().data or [])
    if not rows:
        raise _bad("Recording not found.", 404)
    return rows[0]


@router.get("/recordings")
def list_recordings(ctx: dict = Depends(require_view)):
    tenant_id = ctx["tenant_id"]
    db = get_supabase()
    rows = (db.table(RECORDINGS).select(_RECORDING_COLUMNS).eq("tenant_id", tenant_id).is_("deleted_at", "null")
            .order("created_at", desc=True).limit(MAX_RECORDINGS).execute().data or [])
    used = _used_counts(db, tenant_id, [r["id"] for r in rows])
    return [_recording_view(r, used[r["id"]]) for r in rows]


@router.post("/recordings")
async def save_recording(file: UploadFile = File(...), name: str | None = Form(default=None),
                         ctx: dict = Depends(require_manage)):
    tenant_id = ctx["tenant_id"]
    _require_enabled(tenant_id)
    db = get_supabase()
    live = db.table(RECORDINGS).select("id", count="exact").eq("tenant_id", tenant_id).is_("deleted_at", "null").limit(1).execute()
    if (live.count or 0) >= MAX_RECORDINGS:
        raise _bad(f"You can keep up to {MAX_RECORDINGS} recordings. Please delete one you no longer use first.")
    url, seconds, file_name = await _check_and_store_audio(file, tenant_id)
    title = (name or "").strip() or file_name.rsplit(".", 1)[0]
    row = {"tenant_id": tenant_id, "name": title[:120] or "Recording", "audio_url": url, "audio_seconds": seconds,
           "file_name": file_name}
    if ctx.get("user_id"):
        row["created_by"] = ctx["user_id"]
    try:
        saved = db.table(RECORDINGS).insert(row).execute().data[0]
    except Exception:
        logger.exception("bulk calls: saving a recording row failed for tenant %s", tenant_id)
        raise _bad("We could not save your recording. Please try again in a minute.", 502)
    return _recording_view(saved, 0)


@router.delete("/recordings/callback-greeting")
def stop_callback_greeting(ctx: dict = Depends(require_manage)):
    """No greeting: someone who calls back hears only the campaign recording. Must stay above the
    /recordings/{recording_id} routes, or "callback-greeting" would be read as a recording id."""
    tenant_id = ctx["tenant_id"]
    get_supabase().table(RECORDINGS).update({"callback_greeting": False}).eq("tenant_id", tenant_id) \
        .eq("callback_greeting", True).execute()
    return {"ok": True}


@router.put("/recordings/{recording_id}/callback-greeting")
def use_as_callback_greeting(recording_id: str, ctx: dict = Depends(require_manage)):
    """This recording plays first when someone calls the Bulk Calls number back (migration 387). One per client:
    the old one is cleared first, because the database allows only one (unique index).
    Example: Astro Tamil marks "Thanks for calling" -> Ravi rings back and hears it before the Pongal recording."""
    tenant_id = ctx["tenant_id"]
    db = get_supabase()
    row = _live_recording(db, tenant_id, recording_id)
    old = (db.table(RECORDINGS).update({"callback_greeting": False}).eq("tenant_id", tenant_id)
           .eq("callback_greeting", True).execute().data or [])
    try:
        won = (db.table(RECORDINGS).update({"callback_greeting": True}).eq("id", row["id"]).eq("tenant_id", tenant_id)
               .is_("deleted_at", "null").execute().data)
    except Exception:  # two people chose at the same moment: the other one's choice stands
        logger.warning("bulk calls: greeting not saved for tenant %s", tenant_id, exc_info=True)
        raise _bad("Someone else just chose a greeting. Please refresh and try again.", 409)
    if not won:  # deleted in the meantime: put the old greeting back rather than leave none
        for r in old:
            db.table(RECORDINGS).update({"callback_greeting": True}).eq("id", r["id"]).eq("tenant_id", tenant_id) \
                .is_("deleted_at", "null").execute()
        raise _bad("Recording not found.", 404)
    return _recording_view({**row, "callback_greeting": True}, _used_counts(db, tenant_id, [row["id"]])[row["id"]])


@router.patch("/recordings/{recording_id}")
def rename_recording(recording_id: str, body: RecordingRename, ctx: dict = Depends(require_manage)):
    tenant_id = ctx["tenant_id"]
    db = get_supabase()
    row = _live_recording(db, tenant_id, recording_id)
    title = body.name.strip()
    if not title:
        raise _bad("Please give the recording a name.")
    won = (db.table(RECORDINGS).update({"name": title}).eq("id", row["id"]).eq("tenant_id", tenant_id)
           .is_("deleted_at", "null").execute().data)
    if not won:
        raise _bad("Recording not found.", 404)
    return _recording_view({**row, "name": title}, _used_counts(db, tenant_id, [row["id"]])[row["id"]])


@router.delete("/recordings/{recording_id}")
def delete_recording(recording_id: str, ctx: dict = Depends(require_manage)):
    """Hides the recording from the library. The file stays: campaigns made with it still play it."""
    tenant_id = ctx["tenant_id"]
    db = get_supabase()
    row = _live_recording(db, tenant_id, recording_id)
    db.table(RECORDINGS).update({"deleted_at": _now()}).eq("id", row["id"]).eq("tenant_id", tenant_id).execute()
    return {"ok": True}


# ── preview and create ────────────────────────────────────────────────────────

@router.post("/preview")
def preview_audience(body: AudienceIn, ctx: dict = Depends(require_view)):
    return _stats(_build_audience(get_supabase(), ctx, body))


def _source_of(body: AudienceIn) -> tuple[str, str | None]:
    """(kind, label) of one list. Example: a group -> ("group", "Chennai leads"); a file -> ("csv",
    "chennai-dec.csv"); pasted numbers, or contacts with no source -> ("paste", None)."""
    name = (body.source_name or "").strip() or None
    if body.group_id:
        return "group", name
    if body.source == "csv":
        return "csv", name
    return "paste", None


def _new_batch(db, ctx: dict, campaign_id: str, kind: str, name: str | None, audience: "_Audience",
               skipped_already: int = 0) -> str:
    """One batch row for one list of people entering a campaign. Returns its id."""
    row = {"campaign_id": campaign_id, "tenant_id": ctx["tenant_id"], "source_kind": kind,
           "source_name": name[:120] if name else None, "added_count": len(audience.people),
           "skipped_already": skipped_already, "skipped_do_not_call": audience.skipped_do_not_call,
           "skipped_invalid": audience.skipped_invalid}
    if ctx.get("user_id"):
        row["created_by"] = ctx["user_id"]
    return db.table(BATCHES).insert(row).execute().data[0]["id"]


def _insert_calls(db, tenant_id: str, campaign_id: str, people: list[dict], batch_id: str) -> None:
    rows = [{"campaign_id": campaign_id, "tenant_id": tenant_id, "lead_id": p["lead_id"], "phone": p["phone"],
             "name": p["name"], "status": QUEUED, "batch_id": batch_id,
             **({"contact_values": p["values"]} if p.get("values") else {})}
            for p in people]
    for i in range(0, len(rows), INSERT_CHUNK):
        db.table(CALLS).insert(rows[i:i + INSERT_CHUNK]).execute()


def _uses_connect(on_interested: str, key_actions: dict | None) -> bool:
    return on_interested == ON_CONNECT or KEY_CONNECT in (key_actions or {}).values()


def _require_telecaller_for_connect(db, tenant_id: str, on_interested: str, key_actions: dict | None = None) -> None:
    """Live connect needs someone to ring. Example: AstroTamil picks "connect" (for key 1 or key 2) but no
    telecaller has a mobile saved (Lakshmi has none) -> 400 now, instead of every pressed key silently
    falling back to the call-back list."""
    if _uses_connect(on_interested, key_actions) and not count_ready_telecallers(db, tenant_id).get("with_mobile"):
        raise _bad("Add a mobile number for at least one telecaller to use live connect.")


def _checked_key_actions(raw: dict | None) -> dict | None:
    """Keys other than 1: single digits 0, 2 to 9. Anything else is a 400 (never silently dropped, so the client
    sees that key 1 cannot be changed). Example: {"2": "callback", "9": "stop"} -> same; {"1": "stop"} -> 400."""
    for key in raw or {}:
        if len(key) != 1 or key not in "023456789":
            raise _bad("Key 1 always means interested. Choose other keys 0, 2 to 9.")
    return clean_key_actions(raw)


def _create_draft(db, ctx: dict, name: str, audio_url: str, audio_seconds: int | None,
                  audience: _Audience, caller_id: str, on_interested: str = ON_CALLBACK,
                  recording_id: str | None = None, key_actions: dict | None = None,
                  mode: str = MODE_RECORDING, ai_settings: dict | None = None,
                  interested_assign: str = "shared", source_kind: str = "first",
                  source_name: str | None = None) -> dict:
    """One 'draft' campaign plus one 'queued' call row per person. Zero people = 400."""
    if not audience.people:
        raise _bad("Nobody is left to call. Everyone was skipped (do-not-call or not a real phone number).")
    tenant_id = ctx["tenant_id"]
    row = {"tenant_id": tenant_id, "name": name, "audio_url": audio_url, "audio_seconds": audio_seconds,
           "caller_id": caller_id, "status": DRAFT, "total_count": len(audience.people),
           "on_interested": on_interested,
           # An AI campaign hands interested people to the AI, so the call-back list choice does not apply.
           "interested_assign": "shared" if on_interested == ON_AI else interested_assign}
    if recording_id:
        row["recording_id"] = recording_id
    if key_actions:
        row["key_actions"] = key_actions
    if mode != MODE_RECORDING:
        row["mode"] = mode
    if ai_settings:
        row["ai_settings"] = ai_settings
    if ctx.get("user_id"):
        row["created_by"] = ctx["user_id"]
    campaign_id = db.table(CAMPAIGNS).insert(row).execute().data[0]["id"]
    try:
        batch_id = _new_batch(db, ctx, campaign_id, source_kind, source_name, audience)
        _insert_calls(db, tenant_id, campaign_id, audience.people, batch_id)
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
    if body.audio_url and body.recording_id:
        raise _bad("Pick a saved recording or upload one.")
    # A recording campaign must have a recording; an AI campaign only when its "AI is down" choice plays it.
    if body.mode == MODE_RECORDING and not (body.audio_url or body.recording_id):
        raise _bad("Pick a saved recording or upload one.")
    key_actions = _checked_key_actions(body.key_actions)
    db = get_supabase()
    ai_settings = _checked_ai_settings(db, tenant_id, config, body.mode, body.on_interested, body.ai_settings,
                                       bool(body.audio_url or body.recording_id))
    audio_url = audio_seconds = recording_id = None
    if body.recording_id:
        recording = _live_recording(db, tenant_id, body.recording_id)
        audio_url, audio_seconds, recording_id = recording["audio_url"], recording.get("audio_seconds"), recording["id"]
    elif body.audio_url:
        _check_audio_url(db, tenant_id, body.audio_url)
        audio_url, audio_seconds = body.audio_url, body.audio_seconds
    audience = _build_audience(db, ctx, body)
    _require_telecaller_for_connect(db, tenant_id, body.on_interested, key_actions)
    kind, source_name = _source_of(body)
    return _create_draft(db, ctx, name, audio_url, audio_seconds, audience, config.caller_id,
                         body.on_interested, recording_id, key_actions, body.mode, ai_settings, body.interested_assign,
                         kind, source_name)


# ── one campaign: read, start, stop, call again ───────────────────────────────

_SUMMARY_COLUMNS = ("id,name,status,stop_reason,total_count,audio_seconds,caller_id,created_at,started_at,finished_at,"
                    "on_interested,interested_assign,scheduled_for,recording_id,key_actions,mode,ai_settings")
_CALL_COLUMNS = ("id,name,phone,status,result,ended_at,connect_status,live_status,digits,contact_values,"
                 "call_kind,ai_reason,ai_note,ai_handover,batch_id,hangup_reason")
_COUNT_KEYS = (QUEUED, DIALING, INTERESTED, NOT_INTERESTED, NO_ANSWER, CANCELLED, "talked_live", "connect_missed")


_REMOVED = "removed"   # voice_campaign_calls.hangup_reason: the client took this waiting person out


def _contains(text: str) -> str:
    """An ilike pattern for "the value contains this", with what was typed read as plain text.
    PostgREST also treats * as a wildcard and offers no escape for it, so it is dropped."""
    escaped = text.replace("*", "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _get_campaign(db, tenant_id: str, campaign_id: str, columns: str = _SUMMARY_COLUMNS,
                  include_deleted: bool = False) -> dict:
    """This client's campaign. A deleted one is "not found", unless include_deleted."""
    cid = _uuid_or_404(campaign_id, "That campaign")
    query = db.table(CAMPAIGNS).select(columns).eq("id", cid).eq("tenant_id", tenant_id)
    if not include_deleted:
        query = query.is_("deleted_at", "null")
    rows = query.limit(1).execute().data or []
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


def _costs(db, tenant_id: str, campaign_ids: list[str]) -> dict[str, float]:
    """campaign id -> rupees spent (the person's side plus a telecaller's side), one answer for the whole page.
    A campaign with no calls yet, or a failed read, shows 0: the page must still load."""
    if not campaign_ids:
        return {}
    try:
        rows = db.rpc("voice_campaign_costs", {"p_tenant_id": tenant_id, "p_campaign_ids": campaign_ids}).execute().data
    except Exception:
        logger.warning("bulk calls: campaign costs failed for tenant %s, showing zeros", tenant_id, exc_info=True)
        return {}
    return {r["campaign_id"]: round(float(r.get("rupees") or 0), 2) for r in rows or [] if r.get("campaign_id")}


def _summary(row: dict, counts: dict[str, int], cost_inr: float = 0) -> dict:
    keys = _SUMMARY_COLUMNS.split(",")
    return {**{k: row.get(k) for k in keys}, "on_interested": row.get("on_interested") or ON_CALLBACK,
            "interested_assign": row.get("interested_assign") or "shared",
            "mode": row.get("mode") or MODE_RECORDING, "counts": counts, "cost_inr": cost_inr}


def _is_held(summary: dict) -> bool:
    """Running, someone still waiting, and none of its calls ringing: the client deserves a reason.
    Example: Myphone at 9:16 pm, 1 queued, 0 dialing -> held. A campaign using all 4 lines itself is not."""
    counts = summary.get("counts") or {}
    return summary.get("status") == RUNNING and counts.get("queued", 0) > 0 and counts.get("dialing", 0) == 0


def _with_waiting(db, tenant_id: str, summaries: list[dict]) -> list[dict]:
    """Adds "waiting" to every summary: why its calls are held, or None. Reads the reason at most once
    per request, and only when some campaign is held."""
    from app.services.voice_campaign_dispatcher import waiting_reason
    held = [_is_held(s) for s in summaries]
    reason = waiting_reason(db, tenant_id, _is_paused(db)) if any(held) else None
    for s, is_held in zip(summaries, held):
        s["waiting"] = reason if is_held else None
    return summaries


async def _kick_dispatcher() -> None:
    """Start the first calls now. Runs after the reply is sent, so a slow Piopiy never hangs the
    Start button; if it fails, the every-minute scheduler job picks the campaign up anyway."""
    try:
        from app.services import voice_campaign_dispatcher
        await voice_campaign_dispatcher.dispatch_once()
    except Exception:
        logger.exception("bulk calls: first dispatch failed (the scheduler retries within a minute)")


class StartIn(BaseModel):
    scheduled_for: datetime | None = None   # ISO time with its offset, e.g. "2026-12-02T10:00:00+05:30"


def _check_start_time(when: datetime, rules: dict) -> str:
    """The start time of a scheduled campaign, as a UTC ISO string. 400 with a plain sentence when it is not
    between 2 minutes and 30 days away, or when its India-time clock is outside this client's calling hours.
    Example: hours 9 am-9 pm: Friday 10:00 am IST -> fine; 8:30 am or 11 pm -> "Calls can only start from 9 am to 9 pm ..."."""
    if when.tzinfo is None:
        raise _bad("Please include the time zone in the start time.")
    now = _utcnow()
    if when < now + timedelta(minutes=2):
        raise _bad("Pick a start time at least 2 minutes from now.")
    if when > now + timedelta(days=30):
        raise _bad("Pick a start time within the next 30 days.")
    if not within_calling_hours(rules, when):
        raise _bad(f"Calls can only start from {calling_hours_label(rules)} India time. Please pick a time in that window.")
    return when.astimezone(timezone.utc).isoformat()


@router.post("/{campaign_id}/start")
def start_campaign(campaign_id: str, background_tasks: BackgroundTasks, body: StartIn | None = None,
                   ctx: dict = Depends(require_manage)):
    tenant_id = ctx["tenant_id"]
    db = get_supabase()
    row = _get_campaign(db, tenant_id, campaign_id)
    if row["status"] != DRAFT:
        raise _bad("This campaign was already started or stopped.", 409)
    _require_enabled(tenant_id)
    if body and body.scheduled_for:
        when = _check_start_time(body.scheduled_for, get_rules(db, tenant_id))
        won = (db.table(CAMPAIGNS).update({"status": SCHEDULED, "scheduled_for": when})
               .eq("id", row["id"]).eq("tenant_id", tenant_id).eq("status", DRAFT).execute().data)
        if not won:
            raise _bad("This campaign was already started or stopped.", 409)
        return {"id": row["id"], "status": SCHEDULED, "scheduled_for": when}   # the dispatcher starts it at that time
    won = (db.table(CAMPAIGNS).update({"status": RUNNING, "started_at": _now()})
           .eq("id", row["id"]).eq("tenant_id", tenant_id).eq("status", DRAFT).execute().data)
    if not won:
        raise _bad("This campaign was already started or stopped.", 409)
    background_tasks.add_task(_kick_dispatcher)
    return {"id": row["id"], "status": RUNNING}


def _cancel_waiting(db, tenant_id: str, campaign_id: str) -> None:
    """People still waiting are cancelled; calls already ringing finish on their own."""
    (db.table(CALLS).update({"status": CANCELLED}).eq("campaign_id", campaign_id)
     .eq("tenant_id", tenant_id).eq("status", QUEUED).execute())


@router.post("/{campaign_id}/stop")
def stop_campaign(campaign_id: str, ctx: dict = Depends(require_manage)):
    tenant_id = ctx["tenant_id"]
    db = get_supabase()
    row = _get_campaign(db, tenant_id, campaign_id)
    if row["status"] not in (RUNNING, DRAFT, SCHEDULED):
        raise _bad("This campaign is already finished or stopped.", 409)
    won = (db.table(CAMPAIGNS).update({"status": STOPPED, "stop_reason": "client", "finished_at": _now()})
           .eq("id", row["id"]).eq("tenant_id", tenant_id).in_("status", [RUNNING, DRAFT, SCHEDULED]).execute().data)
    if not won:
        raise _bad("This campaign is already finished or stopped.", 409)
    _cancel_waiting(db, tenant_id, row["id"])
    return {"id": row["id"], "status": STOPPED}


@router.post("/{campaign_id}/discard")
def discard_draft(campaign_id: str, ctx: dict = Depends(require_manage)):
    """Throw away a campaign that never started. Only a draft: a teammate may have started it meanwhile."""
    tenant_id = ctx["tenant_id"]
    db = get_supabase()
    row = _get_campaign(db, tenant_id, campaign_id, "id")
    now = _now()
    won = (db.table(CAMPAIGNS).update({"status": STOPPED, "stop_reason": "client", "finished_at": now, "hidden_at": now})
           .eq("id", row["id"]).eq("tenant_id", tenant_id).eq("status", DRAFT).execute().data)
    if not won:
        raise _bad("This campaign was already started. Refresh the page.", 409)
    _cancel_waiting(db, tenant_id, row["id"])
    return {"id": row["id"], "status": STOPPED}


@router.get("/")
def list_campaigns(hidden: bool = False, q: str | None = Query(None, max_length=120),
                   ctx: dict = Depends(require_view)):
    """The newest 50 campaigns on show (or, with hidden=true, the hidden ones) and how many are hidden.
    q: only those whose name contains it, so an older campaign can still be found."""
    tenant_id = ctx["tenant_id"]
    db = get_supabase()
    query = db.table(CAMPAIGNS).select(_SUMMARY_COLUMNS).eq("tenant_id", tenant_id).is_("deleted_at", "null")
    query = query.not_.is_("hidden_at", "null") if hidden else query.is_("hidden_at", "null")
    if term := (q or "").strip():
        query = query.ilike("name", _contains(term))
    rows = query.order("created_at", desc=True).limit(50).execute().data or []
    hidden_count = (db.table(CAMPAIGNS).select("id", count="exact").eq("tenant_id", tenant_id)
                    .is_("deleted_at", "null").not_.is_("hidden_at", "null").limit(1).execute().count or 0)
    ids = [r["id"] for r in rows]
    counts, costs = _counts(db, tenant_id, ids), _costs(db, tenant_id, ids)
    return {"campaigns": _with_waiting(db, tenant_id, [_summary(r, counts[r["id"]], costs.get(r["id"], 0)) for r in rows]),
            "hidden_count": hidden_count}


class DeleteIn(BaseModel):
    ids: list[uuid.UUID] = Field(min_length=1, max_length=50)   # the list shows 50


@router.post("/delete")
def delete_campaigns(body: DeleteIn, ctx: dict = Depends(require_manage)):
    """Delete the ticked campaigns for good. Running and scheduled ones are skipped (stop them first).
    The rows stay, only marked: their calls still count in this month's bill.
    Example: "Pongal offer" (done) and "Diwali" (running) ticked -> {"deleted": [pongal], "skipped": 1}."""
    tenant_id = ctx["tenant_id"]
    db = get_supabase()
    ids = list({str(i) for i in body.ids})
    # One update: a campaign that started calling a moment ago no longer matches. A draft becomes 'stopped'
    # here too, so a Start pressed at the same moment cannot win.
    won = (db.table(CAMPAIGNS).update({"status": STOPPED, "deleted_at": _now()}).eq("tenant_id", tenant_id)
           .in_("id", ids).in_("status", [DRAFT, DONE, STOPPED]).is_("deleted_at", "null").execute().data or [])
    deleted = [r["id"] for r in won]
    if deleted:
        (db.table(CALLS).update({"status": CANCELLED}).eq("tenant_id", tenant_id)
         .in_("campaign_id", deleted).eq("status", QUEUED).execute())
    return {"deleted": deleted, "skipped": len(ids) - len(deleted)}


class HideIn(BaseModel):
    hidden: bool


@router.post("/{campaign_id}/hide")
def hide_campaign(campaign_id: str, body: HideIn, ctx: dict = Depends(require_manage)):
    """Take a finished or stopped campaign off the list, or put it back. Nothing is deleted: its calls still
    count in this month's bill."""
    tenant_id = ctx["tenant_id"]
    db = get_supabase()
    row = _get_campaign(db, tenant_id, campaign_id, "id,status")
    query = (db.table(CAMPAIGNS).update({"hidden_at": _now() if body.hidden else None})
             .eq("id", row["id"]).eq("tenant_id", tenant_id))
    if body.hidden:
        query = query.in_("status", [DONE, STOPPED])
    if not query.execute().data:
        raise _bad("Stop this campaign first, then hide it.", 409)
    return {"id": row["id"], "hidden": body.hidden}


class CampaignPatch(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    scheduled_for: datetime | None = None   # a new start time, for a campaign still waiting to start


@router.patch("/{campaign_id}")
def update_campaign(campaign_id: str, body: CampaignPatch, ctx: dict = Depends(require_manage)):
    """Rename a campaign, or move the start time of one that has not started."""
    tenant_id = ctx["tenant_id"]
    db = get_supabase()
    row = _get_campaign(db, tenant_id, campaign_id, "id")
    changes: dict = {}
    if body.name is not None:
        if not body.name.strip():
            raise _bad("Please give the campaign a name.")
        changes["name"] = body.name.strip()
    if body.scheduled_for:
        _require_enabled(tenant_id)
        changes["scheduled_for"] = _check_start_time(body.scheduled_for, get_rules(db, tenant_id))
    if not changes:
        raise _bad("Nothing to change.")
    query = db.table(CAMPAIGNS).update(changes).eq("id", row["id"]).eq("tenant_id", tenant_id)
    if body.scheduled_for:   # the dispatcher may be starting it at this very moment
        query = query.eq("status", SCHEDULED)
    if not query.execute().data:
        raise _bad("This campaign has already started, so its time cannot change.", 409)
    return {"id": row["id"], **changes}


@router.post("/{campaign_id}/calls/{call_id}/remove")
def remove_waiting_call(campaign_id: str, call_id: str, ctx: dict = Depends(require_manage)):
    """Take one person who has not been rung yet out of the queue. Their row stays, marked as removed."""
    tenant_id = ctx["tenant_id"]
    db = get_supabase()
    cid = _get_campaign(db, tenant_id, campaign_id, "id")["id"]
    call_id = _uuid_or_404(call_id, "That person")
    found = (db.table(CALLS).select("id,replaces_id").eq("id", call_id).eq("campaign_id", cid)
             .eq("tenant_id", tenant_id).limit(1).execute().data or [])
    if not found:
        raise _bad("That person was not found.", 404)
    removed = (db.table(CALLS).update({"status": CANCELLED, "hangup_reason": _REMOVED}).eq("id", call_id)
               .eq("campaign_id", cid).eq("tenant_id", tenant_id).eq("status", QUEUED).execute().data)
    if not removed:
        raise _bad("This person is already being called, or was already called.", 409)
    # A repeat call: migration 382 brings the earlier row back. If that one never rang either, mark it too.
    if earlier := found[0].get("replaces_id"):
        (db.table(CALLS).update({"hangup_reason": _REMOVED}).eq("id", earlier).eq("tenant_id", tenant_id)
         .eq("status", CANCELLED).execute())
    return {"id": call_id, "removed": True}


def _telecaller_names(db, tenant_id: str, ids: set[str]) -> dict[str, str]:
    """telecaller id -> name for one page of calls, in ONE query (none at all when nobody was connected).
    Example: the page has 3 people Lakshmi talked to -> {"<Lakshmi's id>": "Lakshmi"}."""
    if not ids:
        return {}
    found = db.table("callers").select("id,name").eq("tenant_id", tenant_id).in_("id", list(ids)).execute().data or []
    return {r["id"]: r.get("name") for r in found}


@router.get("/interested")
def list_interested(ctx: dict = Depends(require_any_permission("bulk_calls.view", "telecalling.dialer"))):
    """The Interested page: people who pressed 1, as waiting / mine / others / done today."""
    return interested_pool.list_interested(get_supabase(), ctx["tenant_id"], ctx, datetime.now(timezone.utc))


@router.get("/interested/count")
def interested_count(ctx: dict = Depends(require_any_permission("bulk_calls.view", "telecalling.dialer"))):
    """The number on the Interested tab: pressed-1 people nobody has been given yet."""
    return {"waiting": interested_pool.waiting_count(get_supabase(), ctx["tenant_id"])}


_BATCH_COUNT_KEYS = (INTERESTED, NOT_INTERESTED, NO_ANSWER, QUEUED, DIALING, CANCELLED)


def _batches(db, tenant_id: str, campaign_id: str) -> list[dict]:
    """The lists of people in one campaign, oldest first, each with its own counts and rupees. Example:
    "New year offer" -> [2 Dec first list: 10 interested, 4 Dec chennai-dec.csv: 40 interested, Rs 360].
    A failed count read shows zeros: the results page must still load. With one list the page shows no filter,
    so its counts are not read (the results poll runs every 5 seconds)."""
    rows = (db.table(BATCHES).select("id,created_at,source_kind,source_name,added_count")
            .eq("tenant_id", tenant_id).eq("campaign_id", campaign_id).order("created_at").execute().data or [])
    out = {r["id"]: {**r, "counts": dict.fromkeys(_BATCH_COUNT_KEYS, 0), "cost_inr": 0.0} for r in rows}
    if len(out) < 2:
        return list(out.values())
    try:
        counted = db.rpc("voice_campaign_batch_counts",
                         {"p_tenant_id": tenant_id, "p_campaign_id": campaign_id}).execute().data
    except Exception:
        logger.warning("bulk calls: batch counts failed for campaign %s, showing zeros", campaign_id, exc_info=True)
        counted = []
    for r in counted or []:
        batch = out.get(r.get("batch_id"))
        if batch is None:
            continue
        people = int(r.get("people") or 0)
        for key in (r.get("status"), r.get("result")):
            if key in batch["counts"]:
                batch["counts"][key] += people
        batch["cost_inr"] = round(batch["cost_inr"] + float(r.get("rupees") or 0), 2)
    return list(out.values())


@router.get("/{campaign_id}")
def get_campaign(campaign_id: str, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                 result: str | None = None, batch: str | None = None, q: str | None = Query(None, max_length=60),
                 ctx: dict = Depends(require_view)):
    tenant_id = ctx["tenant_id"]
    if result is not None and result not in RESULTS:
        raise _bad("result must be one of: interested, not_interested, no_answer.")
    db = get_supabase()
    row = _get_campaign(db, tenant_id, campaign_id)
    batches = _batches(db, tenant_id, row["id"])
    if batch is not None and batch not in {b["id"] for b in batches}:
        raise _bad("That list is not part of this campaign.")
    query = (db.table(CALLS).select(_CALL_COLUMNS + ",connect_caller_id", count="exact")
             .eq("campaign_id", row["id"]).eq("tenant_id", tenant_id))
    if result:
        query = query.eq("result", result)
    # One round picked: that round's rows as they were. Otherwise each person once, their latest call.
    query = query.eq("batch_id", batch) if batch else query.is_("replaced_at", "null")
    if term := (q or "").strip():   # "+91 99655" searches numbers, "meen" searches names
        digits = re.sub(r"[\s+()\-]", "", term)
        column, needle = ("phone", digits) if digits.isdigit() else ("name", term)
        query = query.ilike(column, _contains(needle))
    page = query.order("created_at").order("id").range(offset, offset + limit - 1).execute()
    rows = page.data or []
    names = _telecaller_names(db, tenant_id, {c["connect_caller_id"] for c in rows if c.get("connect_caller_id")})
    calls = [{**{k: c.get(k) for k in _CALL_COLUMNS.split(",")},
              "connect_caller_name": names.get(c.get("connect_caller_id"))} for c in rows]
    counts = _counts(db, tenant_id, [row["id"]])[row["id"]]
    total = page.count if page.count is not None else len(calls)
    cost = _costs(db, tenant_id, [row["id"]]).get(row["id"], 0)
    summary = _with_waiting(db, tenant_id, [_summary(row, counts, cost)])[0]
    ai_meter = (campaign_meter(db, tenant_id, row["id"])
                if _uses_ai(summary["mode"], summary["on_interested"]) else None)
    return {"campaign": summary, "calls": calls, "total_calls": total, "ai_meter": ai_meter, "batches": batches}


@router.get("/{campaign_id}/calls/{call_id}/ai")
def get_call_conversation(campaign_id: str, call_id: str, ctx: dict = Depends(require_view)):
    """What the AI and one person said on one call. Example: Ravi's call in "Pongal offer" -> the summary and
    the line-by-line transcript (empty when the client chose "summary only" or "none" on the Call AI page)."""
    tenant_id = ctx["tenant_id"]
    db = get_supabase()
    cid = _get_campaign(db, tenant_id, campaign_id, "id")["id"]
    call_id = _uuid_or_404(call_id, "That call")
    calls = (db.table(CALLS).select("id").eq("id", call_id).eq("campaign_id", cid).eq("tenant_id", tenant_id)
             .limit(1).execute().data or [])
    rows = (db.table(AI_CALLS).select("summary,transcript").eq("call_row_id", call_id).eq("tenant_id", tenant_id)
            .limit(1).execute().data or []) if calls else []
    if not rows:
        raise _bad("There is no AI conversation for that call.", 404)
    return {"summary": rows[0].get("summary"), "transcript": rows[0].get("transcript") or []}


@router.post("/{campaign_id}/call-no-answers-again")
def call_no_answers_again(campaign_id: str, ctx: dict = Depends(require_manage)):
    tenant_id = ctx["tenant_id"]
    db = get_supabase()
    old = _get_campaign(db, tenant_id, campaign_id,
                        columns="id,name,status,audio_url,audio_seconds,on_interested,interested_assign,recording_id,key_actions,mode,ai_settings")
    if old["status"] not in (DONE, STOPPED):
        raise _bad("You can call the people who did not answer once the campaign has finished or been stopped.", 409)
    config = _require_enabled(tenant_id)
    mode = old.get("mode") or MODE_RECORDING
    if _uses_ai(mode, old.get("on_interested") or ON_CALLBACK) and not config.ai_enabled:
        raise _bad(AI_OFF, 403)
    rows = _paged(lambda: db.table(CALLS).select("id,phone,name,lead_id").eq("tenant_id", tenant_id)
                  .eq("campaign_id", old["id"]).eq("result", NO_ANSWER).is_("replaced_at", "null"))
    if not rows:
        raise _bad("Nobody missed this call, so there is no one to call again.")
    audience = _filter_people(db, tenant_id, rows)
    on_interested = old.get("on_interested") or ON_CALLBACK
    # The choice is not shown on this path, so never refuse here. Every telecaller mobile was removed
    # since the first campaign: same as "nobody is free", people who press 1 get a call-back.
    key_actions = clean_key_actions(old.get("key_actions"))
    if _uses_connect(on_interested, key_actions) and not count_ready_telecallers(db, tenant_id).get("with_mobile"):
        on_interested = ON_CALLBACK if on_interested == ON_CONNECT else on_interested
        key_actions = {k: (KEY_CALLBACK if v == KEY_CONNECT else v) for k, v in (key_actions or {}).items()} or None
    name = f"{old['name'][:112]} (again)"
    return _create_draft(db, ctx, name, old.get("audio_url"), old.get("audio_seconds"), audience, config.caller_id,
                         on_interested, old.get("recording_id"), key_actions, mode, old.get("ai_settings"),
                         old.get("interested_assign") or "shared", "again", old["name"])


# ── add numbers to a campaign that already exists (migration 370) ─────────────

class AddNumbersIn(AudienceIn):
    scheduled_for: datetime | None = None   # done/stopped campaigns only: None = start calling now


_ADD_COLUMNS = "id,name,status,stop_reason,on_interested,mode,scheduled_for"
_SAVE_FAILED = "We could not save the list of people. Nothing was added. Please try again."


def _new_people(db, tenant_id: str, campaign_id: str, audience: _Audience) -> tuple[list[dict], int]:
    """(people not yet in this campaign, how many already were). Phones are bare digits on both sides.
    Example: the paste has 9840671232 and 6383269437; 919840671232 already has a row -> ([6383269437], 1)."""
    keys = [p["phone"] for p in audience.people]
    have: set[str] = set()
    for i in range(0, len(keys), 100):
        chunk = keys[i:i + 100]
        rows = _paged(lambda chunk=chunk: db.table(CALLS).select("id,phone").eq("tenant_id", tenant_id)
                      .eq("campaign_id", campaign_id).in_("phone", chunk))
        have.update(r["phone"] for r in rows)
    fresh = [p for p in audience.people if p["phone"] not in have]
    return fresh, len(keys) - len(fresh)


def _require_can_reopen(db, tenant_id: str, row: dict, config) -> None:
    """Raise when a campaign cannot take more calls: AI switched off, or a monthly limit is reached (the
    dispatcher would stop it within a minute and cancel the new people)."""
    reopening = row["status"] in (DONE, STOPPED)
    uses_ai = _uses_ai(row.get("mode") or MODE_RECORDING, row.get("on_interested") or ON_CALLBACK)
    if uses_ai and not config.ai_enabled:
        raise _bad(AI_OFF, 403)
    if (reopening
            and _usage(db, tenant_id, config.monthly_answered_cap)["answered_this_month"] >= config.monthly_answered_cap):
        raise _bad("This month's call limit is reached, so we can't start calling again. "
                   "Please try again next month.", 409)
    if (reopening and (uses_ai or row.get("stop_reason") == "ai_monthly_cap")
            and _ai_usage(db, tenant_id, config.ai_monthly_minutes_cap)["minutes"] >= config.ai_monthly_minutes_cap):
        raise _bad("This month's AI minutes are used up, so we can't start calling again. "
                   "Please try again next month.", 409)


def _reopen(db, tenant_id: str, cid: str, status: str, when: str | None, batch_id: str, stopped_message: str) -> str:
    """Set a campaign going again for a batch just queued, and return the status it ended up in.
    done/stopped -> running now, or scheduled for `when`; running/scheduled stay as they are."""
    reopening = status in (DONE, STOPPED)
    target = (SCHEDULED if when else RUNNING) if reopening else status
    if reopening:
        change = {"status": target, "finished_at": None, "stop_reason": None, "hidden_at": None,
                  **({"scheduled_for": when} if when else {"started_at": _now()})}
        (db.table(CAMPAIGNS).update(change).eq("id", cid).eq("tenant_id", tenant_id).eq("status", status)
         .is_("deleted_at", "null").execute())
    # A delete that got in first reads as 'stopped' here, so the people just queued are cancelled below.
    current = _get_campaign(db, tenant_id, cid, "id,status", include_deleted=True)["status"]
    if current == DONE and target == RUNNING:
        # The dispatcher saw nobody waiting and closed it while we were saving: open it again.
        db.table(CAMPAIGNS).update({"status": RUNNING, "finished_at": None}).eq("id", cid).eq(
            "tenant_id", tenant_id).eq("status", DONE).execute()
        current = _get_campaign(db, tenant_id, cid, "id,status", include_deleted=True)["status"]
    if current == STOPPED:   # Stop was pressed at the same moment: it stands, these people are not called
        db.table(CALLS).update({"status": CANCELLED}).eq("tenant_id", tenant_id).eq("batch_id", batch_id).eq(
            "status", QUEUED).execute()
        raise _bad(stopped_message, 409)
    return current


def _drop_batch(db, tenant_id: str, batch_id: str) -> None:
    """Undo a half-saved add: its call rows, then the batch."""
    db.table(CALLS).delete().eq("tenant_id", tenant_id).eq("batch_id", batch_id).execute()
    db.table(BATCHES).delete().eq("tenant_id", tenant_id).eq("id", batch_id).execute()


@router.post("/{campaign_id}/numbers/preview")
def preview_add_numbers(campaign_id: str, body: AudienceIn, ctx: dict = Depends(require_view)):
    """What "+ Add numbers" would do. Example: 320 in the paste -> total 303, skipped_already 12,
    skipped_do_not_call 3, skipped_invalid 2."""
    tenant_id = ctx["tenant_id"]
    db = get_supabase()
    cid = _get_campaign(db, tenant_id, campaign_id, "id")["id"]
    audience = _build_audience(db, ctx, body, ADD_TOO_MANY)
    fresh, already = _new_people(db, tenant_id, cid, audience)
    return {**_stats(audience.model_copy(update={"people": fresh})), "skipped_already": already}


@router.post("/{campaign_id}/numbers")
def add_numbers(campaign_id: str, body: AddNumbersIn, background_tasks: BackgroundTasks,
                ctx: dict = Depends(require_manage)):
    """Add people to an existing campaign as a new batch. Anyone already in it is skipped, never called twice.
    running -> they join the queue; scheduled -> called at its time; done/stopped -> it runs again now, or is
    scheduled for body.scheduled_for. On a stopped campaign only the new people are called."""
    tenant_id = ctx["tenant_id"]
    db = get_supabase()
    row = _get_campaign(db, tenant_id, campaign_id, _ADD_COLUMNS)
    cid, status = row["id"], row["status"]
    config = _require_enabled(tenant_id)
    if status == DRAFT:
        raise _bad("This campaign has not started yet.", 409)
    _require_can_reopen(db, tenant_id, row, config)
    reopening = status in (DONE, STOPPED)
    when = _check_start_time(body.scheduled_for, get_rules(db, tenant_id)) if reopening and body.scheduled_for else None
    audience = _build_audience(db, ctx, body, ADD_TOO_MANY)
    fresh, already = _new_people(db, tenant_id, cid, audience)
    if not fresh:
        raise _bad("Everyone in this list is already in this campaign, or was skipped.")
    added = audience.model_copy(update={"people": fresh})
    kind, source_name = _source_of(body)
    batch_id = _new_batch(db, ctx, cid, kind, source_name, added, already)
    try:
        _insert_calls(db, tenant_id, cid, fresh, batch_id)
    except Exception as exc:
        _drop_batch(db, tenant_id, batch_id)
        if "23505" in str(exc) or "duplicate key" in str(exc):   # two adds raced on the same phone
            raise _bad("Someone added numbers to this campaign at the same moment. Please try again.", 409)
        logger.exception("voice campaign %s: adding people failed, batch removed", cid)
        raise _bad(_SAVE_FAILED, 500)

    total = (db.table(CALLS).select("id", count="exact").eq("tenant_id", tenant_id).eq("campaign_id", cid)
             .is_("replaced_at", "null").limit(1).execute())
    db.table(CAMPAIGNS).update({"total_count": total.count or 0}).eq("id", cid).eq("tenant_id", tenant_id).execute()
    target = _reopen(db, tenant_id, cid, status, when, batch_id,
                     "This campaign was stopped while adding. The new numbers were not called.")
    # Anything else stands: a scheduled one the dispatcher started meanwhile calls the new people with the rest.
    if target == RUNNING:
        background_tasks.add_task(_kick_dispatcher)
    logger.info("voice campaign %s: %d people added (batch %s), %s", cid, len(fresh), batch_id, target)
    return {"id": cid, "status": target, "added": len(fresh), "skipped_already": already,
            "skipped_do_not_call": added.skipped_do_not_call, "skipped_invalid": added.skipped_invalid,
            "batch_id": batch_id, "scheduled_for": when or row.get("scheduled_for")}


# ── call people again inside the same campaign (migration 382) ────────────────

CallAgainGroup = Literal["no_answer", "never_called", "not_interested", "interested"]


class CallAgainIn(BaseModel):
    groups: list[CallAgainGroup] = Field(min_length=1)
    scheduled_for: datetime | None = None   # None = start calling now


def _call_again_groups(db, tenant_id: str, campaign_id: str) -> dict[str, list[str]]:
    """group -> ids of the current call rows in it, leaving out anyone who said stop.
    Example: {"no_answer": [40 ids], "never_called": [15 ids], "not_interested": [...], "interested": [...]}."""
    rows = _paged(lambda: db.table(CALLS).select("id,phone,status,result,hangup_reason").eq("tenant_id", tenant_id)
                  .eq("campaign_id", campaign_id).is_("replaced_at", "null").in_("status", [CALL_DONE, CANCELLED]))
    leads = _lookup_leads(db, tenant_id, [r["phone"] for r in rows])
    groups: dict[str, list[str]] = {name: [] for name in get_args(CallAgainGroup)}
    for r in rows:
        if not is_blocked(leads.get(r["phone"]) or {}):
            if r["status"] == CANCELLED and r.get("hangup_reason") == _REMOVED:
                continue   # taken out by hand: never rung again by a tick box
            name = "never_called" if r["status"] == CANCELLED else r.get("result")
            if name in groups:
                groups[name].append(r["id"])
    return groups


@router.get("/{campaign_id}/call-again/preview")
def preview_call_again(campaign_id: str, ctx: dict = Depends(require_view)):
    """How many people sit in each tick box."""
    db = get_supabase()
    cid = _get_campaign(db, ctx["tenant_id"], campaign_id, "id")["id"]
    return {name: len(ids) for name, ids in _call_again_groups(db, ctx["tenant_id"], cid).items()}


@router.post("/{campaign_id}/call-again")
def call_again(campaign_id: str, body: CallAgainIn, background_tasks: BackgroundTasks,
               ctx: dict = Depends(require_manage)):
    """Ring the ticked groups again in this campaign, as a new round. The earlier calls are kept."""
    tenant_id = ctx["tenant_id"]
    db = get_supabase()
    row = _get_campaign(db, tenant_id, campaign_id, _ADD_COLUMNS)
    cid, status = row["id"], row["status"]
    if status not in (DONE, STOPPED):
        raise _bad("You can call people again once the campaign has finished or been stopped.", 409)
    config = _require_enabled(tenant_id)
    _require_can_reopen(db, tenant_id, row, config)
    when = _check_start_time(body.scheduled_for, get_rules(db, tenant_id)) if body.scheduled_for else None
    groups = _call_again_groups(db, tenant_id, cid)
    ids = [call_id for name in dict.fromkeys(body.groups) for call_id in groups[name]]
    if not ids:
        raise _bad("There is nobody in those groups to call again.")
    batch_id = _new_batch(db, ctx, cid, "again", None, _Audience(people=[], skipped_do_not_call=0, skipped_invalid=0))
    try:
        added = db.rpc("voice_campaign_call_again", {"p_tenant_id": tenant_id, "p_campaign_id": cid,
                                                     "p_batch_id": batch_id, "p_call_ids": ids}).execute().data
    except Exception:
        logger.exception("voice campaign %s: calling people again failed", cid)
        # A lost reply can mean it was saved: only drop the round if no one is actually in it.
        added = (db.table(CALLS).select("id", count="exact").eq("tenant_id", tenant_id)
                 .eq("batch_id", batch_id).limit(1).execute().count or 0)
        if not added:
            _drop_batch(db, tenant_id, batch_id)
            raise _bad("We could not save this. Nobody was called again. Please try again.", 500)
    if not added:
        _drop_batch(db, tenant_id, batch_id)
        raise _bad("Those people were already queued again. Please refresh the page.", 409)
    try:
        current = _reopen(db, tenant_id, cid, status, when, batch_id,
                          "This campaign was stopped at the same moment. Nobody was called again.")
    except HTTPException:
        raise
    except Exception:
        logger.exception("voice campaign %s: could not start the new round, cancelling it", cid)
        db.table(CALLS).update({"status": CANCELLED}).eq("tenant_id", tenant_id).eq("batch_id", batch_id).eq(
            "status", QUEUED).execute()   # migration 382 puts each person's earlier result back
        raise _bad("We could not start calling. Nobody was called again. Please try again.", 500)
    if current == RUNNING:
        background_tasks.add_task(_kick_dispatcher)
    logger.info("voice campaign %s: %d people queued again (batch %s), %s", cid, added, batch_id, current)
    return {"id": cid, "status": current, "added": added, "batch_id": batch_id, "scheduled_for": when}
