"""Public companion chat API (companion-chat-api). Mounted at /api/v1/companion, no login.

Two doors, both ending in engine.reply / engine.continue_reply:
- /chat, /chat/continue: server to server, "Authorization: Bearer acs_live_...". The tenant
  comes from the key, never from the body. /forget (same key) wipes a deleted profile or account.
- /widget/session, /widget/chat, /widget/chat/continue: the web widget. The body carries the
  character id plus a user id signed by the business's server (app/companion/keys.py). The
  tenant comes from the character, and the signature must match one of THAT tenant's keys.
  /widget/site-visitor signs an id for an anonymous visitor of Anril's own website only.

Only live characters answer here (drafts are tested in the dashboard). Every error is
{"error": "...", "code": "..."}. Logs carry ids and codes, never message text.

Rate limits (in-process, like private_send): 120/min per IP before any DB lookup, 600/min per
business, 20/min per person. /feedback and /widget/feedback have their own 60/min per person.
"""
import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.background import BackgroundTask
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.companion import engine, keys, reply_failure, request_diagnostics, site_visitor, store
from app.companion.models import AppData, AppTool, ReplyLanguage, ToolResult
from app.companion.reply_format import ReplyFormat
from app.companion.tools import MAX_TOOLS, ToolsInvalid
from app.db.supabase import get_supabase
from app.routes.auto_messages import _SlidingWindow, _client_ip
from app.services.audit_log import record_audit_event

logger = logging.getLogger(__name__)

public_router = APIRouter()

IP_PER_MINUTE = 120
TENANT_PER_MINUTE = 600
PERSON_PER_MINUTE = 20
HISTORY_ON_OPEN = 20
TOUCH_EVERY_SECONDS = 60

_ip_limiter = _SlidingWindow(IP_PER_MINUTE, 60)
_tenant_limiter = _SlidingWindow(TENANT_PER_MINUTE, 60)
_person_limiter = _SlidingWindow(PERSON_PER_MINUTE, 60)
# /forget has its own budget: a client's bulk delete job must not use up live chat's limits (or hit them).
FORGET_PER_MINUTE = 600
_forget_limiter = _SlidingWindow(FORGET_PER_MINUTE, 60)
# Thumbs up/down has its own budget, so rating replies never uses up a person's chat limit.
FEEDBACK_PER_MINUTE = 60
_feedback_limiter = _SlidingWindow(FEEDBACK_PER_MINUTE, 60)
_NO_STORE = {"Cache-Control": "no-store"}
_last_touch: dict[str, float] = {}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, headers: dict | None = None):
        self.status, self.code, self.message, self.headers = status, code, message, headers or {}
        self.extra: dict = {}   # more body fields, e.g. a 503's "chips" (_reply)


def _json(content: dict, status: int = 200, headers: dict | None = None) -> JSONResponse:
    return JSONResponse(status_code=status, content=content, headers={**_NO_STORE, **(headers or {})})


def _error(exc: ApiError) -> JSONResponse:
    return _json({**exc.extra, "error": exc.message, "code": exc.code}, exc.status, exc.headers)


_RATE = ApiError(429, "rate_limited", "Too many messages. Try again in a minute.", {"Retry-After": "60"})


def _engine_error(exc: Exception) -> ApiError:
    if isinstance(exc, engine.CompanionNotFound):
        return ApiError(404, "companion_not_found", "Character not found")
    if isinstance(exc, engine.TurnExpired):
        return ApiError(404, "turn_expired", "This tool turn has expired or was already used. Send the message again.")
    if isinstance(exc, ToolsInvalid):
        return ApiError(422, "tools_invalid", str(exc))
    if isinstance(exc, (engine.CompanionPaused, engine.CompanionNotLive)):
        return ApiError(409, "companion_not_live", "This character isn't live yet.")
    if isinstance(exc, engine.CompanionMisconfigured):
        return ApiError(503, "companion_not_configured", "The business hasn't finished setting up its AI model.")
    return ApiError(503, "busy", "The companion is busy right now. Try again in a few seconds.",
                    {"Retry-After": "5"})


# --- request bodies (extra="forbid": a tenant_id in the body is a 422, never used) --------------

UserId = Field(min_length=1, max_length=128)
# Which profile this message is about (AstroTamil: which family chart). Optional; see keys.person_key.
ProfileId = Field(None, min_length=1, max_length=64)
ProfileName = Field(None, max_length=100)
Message = Field(min_length=1, max_length=4000)


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _zone(value: str | None) -> str | None:
    """Optional IANA zone of the person ("Asia/Kolkata", "America/Toronto"): "today" for their memory."""
    if value is None or not value.strip():
        return None
    from app.companion.memory_card import valid_zone
    zone = valid_zone(value)
    if not zone:
        raise ValueError("timezone must be an IANA zone name like 'Asia/Kolkata'")
    return zone


Timezone = Annotated[str | None, Field(None, max_length=64), AfterValidator(_zone)]


class ServerChatIn(_Body):
    companion_id: UUID
    user_id: str = UserId
    profile_id: str | None = ProfileId       # e.g. "p7": one memory per (user, profile)
    profile_name: str | None = ProfileName   # e.g. "Karthik": whose profile (chart) this is
    message: str = Message
    display_name: str | None = Field(None, max_length=100)
    timezone: Timezone = None
    tools: list[AppTool] = Field(default_factory=list, max_length=MAX_TOOLS)
    app_data: AppData = None   # what your app knows about this person (text or a JSON object, up to 12,000 chars)
    reply_format: ReplyFormat | None = None   # opt in to bubbles, chips, a button and a tag (reply_format.py)
    reply_language: ReplyLanguage = None   # "en", "ta", "ta-en" or a name like "English"; None = the character's


class ServerContinueIn(_Body):
    user_id: str = UserId
    profile_id: str | None = ProfileId
    turn_id: UUID
    results: list[ToolResult] = Field(default_factory=list, max_length=MAX_TOOLS)


class ServerForgetIn(_Body):
    user_id: str = UserId
    profile_id: str | None = ProfileId   # given: just this profile; left out: the user and every profile


Rating = Literal["up", "down", "none"]   # "none" takes the rating back


class ServerFeedbackIn(_Body):
    user_id: str = UserId
    profile_id: str | None = ProfileId
    message_id: UUID          # the "message_id" the chat reply came with
    rating: Rating


class ServerFollowupsIn(_Body):
    companion_id: UUID
    user_id: str = UserId
    profile_id: str | None = ProfileId


class WidgetAuthIn(_Body):
    companion_id: UUID
    user_id: str = UserId
    profile_id: str | None = ProfileId   # not signed: it only picks among this signed user's own profiles
    exp: int
    signature: str = Field(min_length=64, max_length=64)


class WidgetChatIn(WidgetAuthIn):
    profile_name: str | None = ProfileName
    message: str = Message
    display_name: str | None = Field(None, max_length=100)
    timezone: Timezone = None
    tools: list[AppTool] = Field(default_factory=list, max_length=MAX_TOOLS)
    app_data: AppData = None
    reply_format: ReplyFormat | None = None
    reply_language: ReplyLanguage = None


class WidgetContinueIn(WidgetAuthIn):
    turn_id: UUID
    results: list[ToolResult] = Field(default_factory=list, max_length=MAX_TOOLS)


class WidgetFeedbackIn(WidgetAuthIn):
    message_id: UUID
    rating: Rating


# --- who is calling ---------------------------------------------------------------------------

def _check_ip(request: Request) -> None:
    if not _ip_limiter.allow(_client_ip(request)):
        raise _RATE


def _valid_person(user_id: str, profile_id: str | None = None) -> str:
    """The person's key (keys.person_key): "u42", or "u42~p7" when the app names a profile."""
    if not keys.valid_user_id(user_id):
        raise ApiError(422, "invalid_user_id", "user_id may use letters, digits and _ . @ : - (up to 128)")
    if profile_id is not None and not keys.valid_profile_id(profile_id):
        raise ApiError(422, "invalid_profile_id", "profile_id may use letters, digits and _ . @ : - (up to 64)")
    return keys.person_key(user_id, profile_id)


def _check_person(tenant_id: str, user_id: str, profile_id: str | None = None) -> str:
    """_valid_person plus the chat rate limits."""
    person_key = _valid_person(user_id, profile_id)
    # Person first: a person over their own limit must not use up the business-wide budget.
    if not _person_limiter.allow(f"{tenant_id}:{user_id}") or not _tenant_limiter.allow(tenant_id):
        raise _RATE
    return person_key


def _check_visitor(request: Request, body: WidgetChatIn) -> None:
    """Anril's own website visitors only (site_visitor.py): a short message, within the spending caps."""
    if len(body.message) > site_visitor.MAX_MESSAGE_CHARS:
        raise ApiError(422, "visitor_message_long",
                       f"Please keep your message under {site_visitor.MAX_MESSAGE_CHARS:,} characters.")
    over = site_visitor.cap_reached(body.user_id, _client_ip(request))
    if over:
        raise ApiError(429, "visitor_limit", over[0], {"Retry-After": str(over[1])})


async def _touch(tenant_id: str, key_id: str) -> None:
    """last_used_at for the Install tab, at most once a minute per key."""
    now = time.monotonic()
    if now - _last_touch.get(key_id, -TOUCH_EVERY_SECONDS) < TOUCH_EVERY_SECONDS:
        return
    _last_touch[key_id] = now
    try:
        await store.touch_api_key(tenant_id, key_id)
    except Exception as exc:
        logger.warning("companion key heartbeat failed (%s)", type(exc).__name__)


async def _server_key(request: Request) -> dict:
    """The active key row behind "Authorization: Bearer acs_live_...". Its tenant_id is the business."""
    _check_ip(request)
    header = request.headers.get("authorization") or ""
    raw = header[7:].strip() if header[:7].lower() == "bearer " else ""
    if not keys.looks_like_key(raw):
        raise ApiError(401, "invalid_key", "Send your secret key as 'Authorization: Bearer acs_live_...'")
    row = await store.find_active_api_key(keys.hash_key(raw))
    if not row:
        raise ApiError(401, "invalid_key", "This key is wrong or was revoked")
    await _touch(row["tenant_id"], row["id"])
    return row


async def _server_tenant(request: Request) -> str:
    return (await _server_key(request))["tenant_id"]


async def _widget_tenant(request: Request, body: WidgetAuthIn) -> str:
    _check_ip(request)
    bad = ApiError(401, "invalid_signature", "The signed user id is wrong or expired. Reload the page.")
    if not site_visitor.may_open(body.user_id, str(body.companion_id)):
        raise bad
    tenant_id = await store.companion_tenant(str(body.companion_id))
    if not tenant_id:
        raise bad   # same answer as a bad signature: don't reveal which character ids exist
    key_id = keys.check_signature(await store.active_key_hashes(tenant_id), body.user_id, body.exp, body.signature)
    if not key_id:
        raise bad
    await _touch(tenant_id, key_id)
    return tenant_id


def _require_text(message: str) -> None:
    if not message.strip():
        raise ApiError(422, "empty_message", "Type a message first")


async def _log_request(row: dict) -> None:
    """Runs after the response is sent. Never raises: a broken log must not break a chat."""
    try:
        await store.log_request(row)
    except Exception as exc:
        logger.warning("companion public api: request log insert failed (%s)", type(exc).__name__)


# The calls that end in an agent reply. Each finished one ("status": "done") is +1 on the business's monthly
# agent_reply counter (Agents -> Usage); a tool pause is not, the reply after the tools is. A failed reply (it has a
# "reason": the customer got the sorry line, nothing saved) is not either.
REPLY_KINDS = frozenset({"chat", "chat_continue", "widget_chat", "widget_continue"})
# Calls made from the visitor's own browser: a failed reply's reason (reply_failure) is dropped there.
BROWSER_KINDS = frozenset({"widget_chat", "widget_continue"})


async def _after_response(row: dict, count_reply: bool, watch: bool = False, reason: str | None = None) -> None:
    """Runs after the response is sent: the request log row, the usage count, then the failed-reply count
    (watch: a finished reply of a known character; reason None = it worked). Never raises."""
    await _log_request(row)
    if count_reply:
        try:
            await store.count_agent_reply(row["tenant_id"])
        except Exception as exc:
            logger.warning("companion public api: usage count failed (%s)", type(exc).__name__)
    if watch:
        await asyncio.to_thread(reply_failure.observe, row["tenant_id"], row["companion_id"], reason)


_failed_request_logs: set[asyncio.Task] = set()


async def _run(call, kind: str, log: dict) -> JSONResponse:
    """Runs one public call and, once the business is known (log["tenant_id"], set by call()),
    queues one companion_request_log row to be written after the response (no message text), plus
    one agent_reply count when the call finished a reply."""
    started = time.monotonic()
    replied, reason = False, None
    outcome, failure_code = "ok", None
    with request_diagnostics.capture(kind in store.REQUEST_KINDS) as diagnostics:
        try:
            result = await call()
            if kind in REPLY_KINDS and isinstance(result, dict) and result.get("status") in ("done", "tool_call"):
                outcome = result["status"]
                replied = outcome == "done"
                if replied:
                    reason = result.get("reason")
                    if reason is not None:
                        failure_code = "reply_unavailable"
            if kind in BROWSER_KINDS and isinstance(result, dict):
                result.pop("reason", None)
            response = _json(result)
        except ApiError as exc:
            failure_code = exc.code
            response = _error(exc)
        except (engine.CompanionError, ToolsInvalid) as exc:
            api = _engine_error(exc)
            failure_code = api.code
            logger.info("companion public api: %s", api.code)
            response = _error(api)
        except Exception:
            if log.get("tenant_id") and diagnostics:
                row = _request_row(kind, log, started, 500, diagnostics)
                row["diagnostics"] = diagnostics.snapshot("error", "internal_error")
                task = asyncio.create_task(_log_request(row))
                _failed_request_logs.add(task)
                task.add_done_callback(_failed_request_logs.discard)
            raise
        if log.get("tenant_id"):
            row = _request_row(kind, log, started, response.status_code, diagnostics)
            if diagnostics:
                row["diagnostics"] = diagnostics.snapshot(outcome, failure_code)
            # A revoked pilot produces a fallback without a provider failure.
            # Unrelated diagnostics (e.g. a memory save failure) do not cancel a delivered reply.
            unavailable = (row.get("diagnostics") or {}).get("failure_code") == "reply_unavailable"
            successful_reply = replied and reason is None and not unavailable
            watch = (successful_reply or (replied and reason is not None)) and bool(row["companion_id"])
            response.background = BackgroundTask(_after_response, row, successful_reply, watch, reason)
    return response


def _request_row(kind: str, log: dict, started: float, status: int,
                 diagnostics: request_diagnostics.Diagnostics | None) -> dict:
    return {
        "tenant_id": log["tenant_id"], "companion_id": log.get("companion_id") or (
            diagnostics.companion_id if diagnostics else None),
        "kind": kind, "external_user_id": log.get("user_id"), "status": status,
        "ms": int((time.monotonic() - started) * 1000),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }


async def _reply(tenant_id: str, person_key: str, body) -> dict:
    """One chat message (/chat and /widget/chat). With a reply_format, a 503 (busy, or no AI model set up) still
    carries the 2 chips every reply shows (engine.error_chips), so the app has a pair under its error line."""
    try:
        result = await engine.reply(str(body.companion_id), tenant_id, person_key, body.message.strip(),
                                    display_name=body.display_name, tools=body.tools, require_live=True,
                                    timezone_name=body.timezone, app_data=body.app_data,
                                    profile_name=body.profile_name, reply_format=body.reply_format,
                                    reply_language=body.reply_language)
    except (engine.CompanionBusy, engine.CompanionMisconfigured) as exc:
        api = _engine_error(exc)
        if body.reply_format is not None:
            api.extra = {"chips": await engine.error_chips(tenant_id, str(body.companion_id), person_key,
                                                           body.message.strip(), body.reply_language)}
        raise api from exc
    return result.model_dump()


# --- server to server -------------------------------------------------------------------------

@public_router.post("/chat")
async def server_chat(body: ServerChatIn, request: Request):
    """{"companion_id", "user_id", "message", "display_name"?, "profile_id"?, "profile_name"?, "timezone"?,
    "tools"?, "app_data"?, "reply_format"?} → the reply,
    or status "tool_call" with a turn_id: run the tools and POST /chat/continue. app_data rides with every
    message (e.g. AstroTamil's chart for this user); a live reply keeps it 7 days with birth date, time and
    place removed (app_data_log.py), to check a wrong answer.
    reply_format {"buttons"?: [{"id", "when", "handoff"?}] (0-6), "questions_left"?}: the reply also carries
    "bubbles" (1-3 short texts), "chips" (always exactly 2 follow-up questions: the first goes on with this
    reply's topic, the second opens another; none repeats what this person asked or tapped in the last 7 days),
    "button" (one of your ids or null) and "tag" ("counted" = count this question; "ask_back", "greeting",
    "off_topic", "need_details", a button id, "handoff" or "failed" = don't). "text" is then the bubbles joined by
    a blank line. Every reply carries its 2 chips, a "failed" one, a hand-off and questions_left 0 included, and a
    503 ("busy", "companion_not_configured") carries "chips" next to "error" too. Without reply_format those four
    are null. "reason" is null, or on a failed reply (tag "failed"; nothing saved) why, e.g. "ai_credits_used_up"
    (reply_failure.REASONS); 3 failed replies in a row alert the owner. The widget never gets it. The format carries over to /chat/continue on its own."""
    log = {"companion_id": str(body.companion_id), "user_id": body.user_id}

    async def call():
        tenant_id = log["tenant_id"] = await _server_tenant(request)
        person_key = _check_person(tenant_id, body.user_id, body.profile_id)
        _require_text(body.message)
        return await _reply(tenant_id, person_key, body)
    return await _run(call, "chat", log)


@public_router.post("/chat/continue")
async def server_continue(body: ServerContinueIn, request: Request):
    log = {"companion_id": None, "user_id": body.user_id}

    async def call():
        tenant_id = log["tenant_id"] = await _server_tenant(request)
        person_key = _check_person(tenant_id, body.user_id, body.profile_id)
        result = await engine.continue_reply(str(body.turn_id), tenant_id, body.results,
                                             external_user_id=person_key, require_live=True)
        return result.model_dump()
    return await _run(call, "chat_continue", log)


@public_router.post("/forget")
async def server_forget(body: ServerForgetIn, request: Request):
    """The business deleted a profile or an account: {"user_id", "profile_id"?} → {"forgotten": bool}.
    With profile_id ("48213" + "104"): that profile's chats and memories, with every character. Without it:
    the user and every profile of theirs ("48213", "48213~101", "48213~104"...). false = they never chatted
    here, not an error, so a delete job can call it for everyone. Server door only: deleting is not the
    phone's job. A reply still being written at that moment may save one message after the wipe; calling
    again clears it. Audited like the dashboard's "Delete this person"."""
    log = {"companion_id": None, "user_id": body.user_id}

    async def call():
        key = await _server_key(request)
        tenant_id = log["tenant_id"] = key["tenant_id"]
        person_key = _valid_person(body.user_id, body.profile_id)
        if not _forget_limiter.allow(tenant_id):
            raise _RATE
        try:
            people = await store.find_person_rows(tenant_id, person_key)
            if people:
                await engine.forget_person(tenant_id, person_key)
        except Exception as exc:   # e.g. the DB dropped mid-wipe: safe to call again, so say "retry"
            logger.warning("companion api forget failed (%s)", type(exc).__name__)
            raise ApiError(503, "busy", "Couldn't finish forgetting. Try again in a few seconds.",
                           {"Retry-After": "5"}) from exc
        for person in people:
            _audit_api_forget(tenant_id, person["id"], key)
        return {"forgotten": bool(people)}
    return await _run(call, "forget", log)


@public_router.post("/followups")
async def server_followups(body: ServerFollowupsIn, request: Request):
    """{"companion_id", "user_id", "profile_id"?} → {"fu1", "fu2", "message_id"}: the 2 follow-up chips of this person's
    newest real answer with this character (reply tag "counted"), never a greeting's, for a home-screen card.
    All three null when they have no such answer yet, or it was not with this business. Server door only, read-only,
    not written to the request log; rate-limited with thumbs feedback."""
    async def call():
        tenant_id = await _server_tenant(request)
        return await _last_followups(tenant_id, str(body.companion_id), body.user_id, body.profile_id)
    return await _run(call, "followups", {})


async def _last_followups(tenant_id: str, companion_id: str, user_id: str, profile_id: str | None) -> dict:
    person_key = _valid_person(user_id, profile_id)
    if not _feedback_limiter.allow(f"{tenant_id}:{user_id}") or not _tenant_limiter.allow(tenant_id):
        raise _RATE
    try:
        person = await store.find_end_user(tenant_id, person_key)
        row = person and await store.last_answer_chips(tenant_id, companion_id, person["id"])
    except Exception as exc:
        logger.warning("companion public api: followups failed (%s)", type(exc).__name__)
        raise ApiError(503, "busy", "Couldn't read the follow-ups. Try again in a few seconds.",
                       {"Retry-After": "5"}) from exc
    chips = (row or {}).get("chips") or []
    if not chips:   # 1 chip is fine: a reply ends with 1 once everything else was used (AstroTamil 8 Dec answer 1)
        return {"fu1": None, "fu2": None, "message_id": None}
    return {"fu1": chips[0], "fu2": chips[1] if len(chips) > 1 else None, "message_id": row["id"]}


async def _rate_reply(tenant_id: str, user_id: str, profile_id: str | None, message_id: UUID, rating: str,
                      companion_id: str | None = None) -> dict:
    """Thumbs up/down on one reply. The reply must be an assistant message in THIS person's own chat
    (and, from the widget, with the character the widget was signed for); anything else is one and the
    same 404, so a caller can't learn which message ids exist. Stores the rating only, never text."""
    person_key = _valid_person(user_id, profile_id)
    # Person first, then the business-wide budget: a leaked key cycling user ids still hits a ceiling.
    if not _feedback_limiter.allow(f"{tenant_id}:{user_id}") or not _tenant_limiter.allow(tenant_id):
        raise _RATE
    missing = ApiError(404, "reply_not_found", "That reply was not found for this user.")
    try:
        person = await store.find_end_user(tenant_id, person_key)
        message = person and await store.find_reply_for_feedback(tenant_id, str(message_id), person["id"])
        if not message or (companion_id and message["companion_id"] != companion_id):
            raise missing
        await store.set_reply_feedback(tenant_id, message, rating)
    except ApiError:
        raise
    except Exception as exc:
        logger.warning("companion public api: feedback failed (%s)", type(exc).__name__)
        raise ApiError(503, "busy", "Couldn't save the rating. Try again in a few seconds.",
                       {"Retry-After": "5"}) from exc
    return {"message_id": str(message_id), "rating": rating}


@public_router.post("/feedback")
async def server_feedback(body: ServerFeedbackIn, request: Request):
    """{"user_id", "profile_id"?, "message_id", "rating": "up" | "down" | "none"} → {"message_id", "rating"}.
    Karthik taps thumbs-down under a Jothidar AI reply: send that reply's message_id with "down". A second
    call changes the rating; "none" takes it back. Not written to the request log (it is not a chat call)."""
    async def call():
        tenant_id = await _server_tenant(request)
        return await _rate_reply(tenant_id, body.user_id, body.profile_id, body.message_id, body.rating)
    return await _run(call, "feedback", {})


def _audit_api_forget(tenant_id: str, end_user_id: str, key: dict) -> None:
    """Same action as the dashboard's forget; the actor is the key (its row id, from find_active_api_key's
    "id, tenant_id"), not a login."""
    try:
        record_audit_event(
            get_supabase(), tenant_id=tenant_id, actor_user_id=None, actor_role="api_key",
            action="tenant.companion_person_forgotten", target_type="companion_end_user",
            target_id=end_user_id, metadata={"via": "api", "key_id": key["id"]},
        )
    except Exception as exc:
        logger.warning("companion api forget audit failed (%s)", type(exc).__name__)


# --- web widget -------------------------------------------------------------------------------

@public_router.post("/widget/site-visitor")
async def site_visitor_pass(request: Request):
    """Anril's own website: a signed pass for one anonymous visitor (site_visitor.py). Creates nothing."""
    async def call():
        _check_ip(request)
        if not site_visitor.mint_limiter.allow(_client_ip(request)):
            raise _RATE
        visitor_pass = await site_visitor.new_pass()
        if not visitor_pass:
            raise ApiError(404, "site_assistant_off", "The assistant isn't available right now.")
        return visitor_pass
    return await _run(call, "site_visitor", {})


@public_router.post("/widget/session")
async def widget_session(body: WidgetAuthIn, request: Request):
    """When the widget opens: the character's name and language, plus this person's last 20
    messages with it (empty for a first visit). Creates nothing."""
    log = {"companion_id": str(body.companion_id), "user_id": body.user_id}

    async def call():
        tenant_id = log["tenant_id"] = await _widget_tenant(request, body)
        person_key = _check_person(tenant_id, body.user_id, body.profile_id)
        companion = await store.get_companion(tenant_id, str(body.companion_id))
        if not companion or companion.get("status") != "live" or companion.get("archived_at"):
            raise ApiError(409, "companion_not_live", "This character isn't live yet.")
        person = await store.find_end_user(tenant_id, person_key)
        history = []
        if person:
            history = await store.recent_messages(tenant_id, companion["id"], person["id"], HISTORY_ON_OPEN)
        return {
            "companion": {"name": companion["name"], "language": companion.get("language")},
            "messages": [{"role": m["role"], "content": m["content"], "mood": m.get("mood"),
                          "created_at": m.get("created_at")} for m in history],
        }
    return await _run(call, "widget_session", log)


@public_router.post("/widget/chat")
async def widget_chat(body: WidgetChatIn, request: Request):
    log = {"companion_id": str(body.companion_id), "user_id": body.user_id}

    async def call():
        tenant_id = log["tenant_id"] = await _widget_tenant(request, body)
        visitor = site_visitor.is_visitor(body.user_id)
        chat = site_visitor.message_only(body) if visitor else body
        person_key = _check_person(tenant_id, chat.user_id, chat.profile_id)
        _require_text(chat.message)
        if visitor:
            _check_visitor(request, chat)
        return await _reply(tenant_id, person_key, chat)
    return await _run(call, "widget_chat", log)


@public_router.post("/widget/chat/continue")
async def widget_continue(body: WidgetContinueIn, request: Request):
    """The page ran the tools (a browser tool can be faked by the user, so tools that touch money
    or other people's data belong on the business's server, through /chat)."""
    log = {"companion_id": None, "user_id": body.user_id}

    async def call():
        tenant_id = log["tenant_id"] = await _widget_tenant(request, body)
        person_key = _check_person(tenant_id, body.user_id, body.profile_id)
        if site_visitor.is_visitor(body.user_id):   # they never get a tool turn to continue
            raise _engine_error(engine.TurnExpired(str(body.turn_id)))
        result = await engine.continue_reply(str(body.turn_id), tenant_id, body.results,
                                             external_user_id=person_key, require_live=True)
        return result.model_dump()
    return await _run(call, "widget_continue", log)


@public_router.post("/widget/feedback")
async def widget_feedback(body: WidgetFeedbackIn, request: Request):
    """Thumbs up/down from the web widget; the reply must be from the character the widget was signed for."""
    async def call():
        tenant_id = await _widget_tenant(request, body)
        return await _rate_reply(tenant_id, body.user_id, body.profile_id, body.message_id, body.rating,
                                 companion_id=str(body.companion_id))
    return await _run(call, "widget_feedback", {})
