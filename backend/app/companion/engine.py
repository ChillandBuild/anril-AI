"""reply(): one companion turn, end to end. The public entry point other modules call.

Flow: load the character → take a load slot → person + conversation →
history → book search (kb.search over the character's collection) and memory in parallel →
build the prompt → LLM → read the mood tag and the [used: n] tag → label the reply
(primary / book / own / chat, decided by code) → save the reply, mood and label → return it.

App-run tools: if the LLM asks for one of the app's tools, the turn is saved as a
pending turn and reply() returns status "tool_call". The app runs the tool and calls
continue_reply(turn_id, results); the load slot is free while it does. At most 3 LLM rounds:
round 3 goes without tools, so the AI has to answer.

reply_format (optional, per request): the reply comes back as chat bubbles, chips, a button and a tag
(reply_format.py). It rides in a paused tool turn's state, so the reply after the tools is shaped too.

Chart guard (companions.chart_guard, astrology characters): the reply's chart claims are checked by code
against the chart the app sent (chart_check.find_wrong). Wrong -> one redo with the wrong facts listed;
still wrong -> the handoff line (basis "handoff"), never a reply with a made-up chart fact.

Logs carry ids, timings and error types only, never message text.
"""
import asyncio
import contextlib
import dataclasses
import json
import logging
import os
import re
import time
import weakref
from contextvars import ContextVar
from datetime import date, datetime, timedelta, timezone

from app.companion import (app_data_log, chart_check, chat_facts, chip_pair, chip_repeats, crisis, friend_guard,
                           memory_card, memory_refresh, memory_search, name_once, playground, playground_ids, promise_check,
                           rule_router, store, trace, verdicts, tools as app_tools)
from app.companion.birth_guard import strip_app_data, strip_birth_text
from app.companion import reply_failure
from app.companion.memory import forget_providers, provider_for
from app.companion.memory_v3 import native_binding, pilot
from app.companion import memory_lab, release_b_aux_spend, release_b_runtime
from app.companion.models import AppTool, CompanionReply, ToolResult
from app.companion import request_diagnostics
from app.companion.reply_clock import clock_enabled, reply_clock
from app.companion.packs import astrology, chip_audience, reply_flags
from app.companion.kb import learning as kb_learning
from app.companion.kb import rewrite as kb_rewrite
from app.companion.kb import search as kb_search
from app.companion.kb.types import KbResult
from app.companion.languages import LANGUAGES
from app.companion.prompt import (build_messages, hide_pasted_chart, label_reply, parse_mood, parse_used, said_talk,
                                  today_block,
                                  split_working, who_block, window_kind, with_reply_language)
from app.companion.reply_format import (ASKED_DAYS, ASKED_MAX, ReplyFormat, crisis_bubbles, drop_code_notes, drop_sentences,
                                        drop_window,
                                        finalize,
                                        drop_format_tags, drop_remedy, place_lines, put_first, read_format, remedy_of,
                                        MAX_BUBBLES, chip_tags, fit_bubbles, split_verdict, strip_tags,
                                        window_of)
from app.services import ai_reply

logger = logging.getLogger(__name__)
HISTORY_LIMIT = 10   # default when a character has no history_messages set
LLM_MAX_TOKENS = 700
# working_step: the hidden working comes first, then the reply. 1,800 was too few: on 3.8 Flash a long
# working used all of it and no reply came (the sorry line), live eval 2026-11-18.
LLM_MAX_TOKENS_WORKING = 3000


def _schedule_memory(companion: dict, end_user_id: str) -> None:
    """After a reply is saved: the card engine's same-day refresh. Release B agents keep their own, and a
    retired or unknown engine gets none."""
    if release_b_runtime.owns_agent(companion.get("tenant_id") or "", companion):
        return
    if store.card_engine_serves(companion):
        with request_diagnostics.capture(False):
            memory_refresh.schedule(companion, end_user_id)  # background; Level 2 only


def _max_tokens(companion: dict) -> int:
    return LLM_MAX_TOKENS_WORKING if (companion or {}).get("working_step") else LLM_MAX_TOKENS
LLM_TEMPERATURE = 0.5
# A when or yes/no question about the chart (prompt.window_kind): asked twice, it should read the chart the same way
# (AstroTamil, 3 Dec 2026: "the verdict changes when I ask again"). Chat keeps 0.5 so it doesn't sound canned.
PREDICTION_TEMPERATURE = 0.2
TOOLS_TEMPERATURE = 0.4   # legacy tool rounds take ai_reply's own default
LLM_PURPOSE = "companion_reply"
SLOT_WAIT_SECONDS = 5.0
ERROR_CHIPS_SECONDS = 2.5   # longest a 503 waits for its 2 chips (error_chips)
# The person's names to take off the start of a line: set by _reply once the character has answered them today
# (name_once.py, AstroTamil item 5); empty on every other path. Reset when reply() returns.
# When the message being answered was sent, for a turn that paused for an app tool: a "forget" in between must win.
_SAID_AT: ContextVar[float | None] = ContextVar("companion_said_at", default=None)
_SAID_ON: ContextVar[str | None] = ContextVar("companion_said_on", default=None)   # the person's own calendar day
_DROP_NAMES: ContextVar[tuple[str, ...]] = ContextVar("companion_drop_names", default=())
# True once the person had a reply today and didn't greet now: an opening greeting is cut (rule 8, eval 8 Dec)
_DROP_GREETING: ContextVar[bool] = ContextVar("companion_drop_greeting", default=False)
# This chat's earlier replies, oldest first: set by _reply from the history so the no-sign line is never worded like
# an earlier one (astrology.vary_no_sign, AstroTamil 8 Dec item 3); empty on every other path. Reset when reply() returns.
_EARLIER_REPLIES: ContextVar[tuple[str, ...]] = ContextVar("companion_earlier_replies", default=())
# The person's message before this one (friend guard V9: an unanswered crisis keeps its safety lines); same lifetime.
_PREVIOUS_MESSAGE: ContextVar[str | None] = ContextVar("companion_previous_message", default=None)
# What the person said this chat plus the memory and app-data sections, for friend_guard.drop_unsaid_dates (V12).
_KNOWN_TEXT: ContextVar[str | None] = ContextVar("companion_known_text", default=None)
# What the person said this chat only (V13: a date after 'next week' must be in their own words).
_SAID_TEXT: ContextVar[str | None] = ContextVar("companion_said_text", default=None)


def _known_text(prompt: list[dict]) -> str:
    """The person's messages plus the system prompt's memory and app-data sections: what a date may come from.
    Not the rest of the system prompt (V12 D5: the character's own rules and settings had a 23 in them)."""
    said = [m["content"] for m in prompt if m.get("role") == "user" and isinstance(m.get("content"), str)]
    system = next((m["content"] for m in prompt if m.get("role") == "system" and isinstance(m.get("content"), str)),
                  "")
    keep = [x for x in system.split("\n\n[") if x.startswith(("ABOUT THIS USER", "APP DATA"))]
    return "\n".join(said + keep)
# This reply's saved-verdict slot (verdicts.py): set by _reply for a when / yes-no question with a topic and a chart;
# None on every other path. Reset when reply() returns.
_VERDICT: ContextVar["verdicts.Slot | None"] = ContextVar("companion_verdict", default=None)
# This reply's temperature: set by _steady once the prompt is built; LLM_TEMPERATURE on every other path.
_TEMPERATURE: ContextVar[float] = ContextVar("companion_temperature", default=LLM_TEMPERATURE)
# This reply's today (the person's, or an eval's pinned day): the linked periods use it to see a good period
# ending within 30 days (Prem, 7 Dec). None = unknown, the window line then names no "next".
_TODAY: ContextVar["date | None"] = ContextVar("companion_today", default=None)
# This person's saved chat facts (person id, record) once the turn's facts are merged: _finish reads the day each
# close-family member's profile line was last shown (AstroTamil 9 Dec, point 2: once per person per day). The
# chat history can't tell: the live row keeps only its last 10 messages. None on paths without a person.
_FACTS: ContextVar["tuple[str, dict] | None"] = ContextVar("companion_facts", default=None)
# Whether the held note may be saved back (clash bubble, family line): only when memory runs ("on").
_FACTS_SAVE: ContextVar[bool] = ContextVar("companion_facts_save", default=False)
# This turn's sensitive question kind (astrology.sensitive_kind): no verdict, no remedy, code's close line last.
_SENSITIVE: ContextVar[str | None] = ContextVar("companion_sensitive", default=None)
# This turn's clash (chat_facts.merge): code's first bubble tells it once, then the normal answer (9 Dec, point 5).
_CLASH: ContextVar["chat_facts.Clash | None"] = ContextVar("companion_clash", default=None)
MAX_ROUNDS = 3

FALLBACK_LINES = {
    "ta-en": "Mannikkavum, ippo konjam technical problem irukku. Konja neram kazhichu thirumba kelunga.",
    "ta": "மன்னிக்கவும், இப்போது ஒரு சிறிய தொழில்நுட்பச் சிக்கல். சிறிது நேரம் கழித்து மீண்டும் கேளுங்கள்.",
    "en": "Sorry, I'm having a small technical problem right now. Please ask me again in a little while.",
}


# What a Strict character (own_reasoning off) says instead of an answer that came from no file, when the
# business has not written its own on the Knowledge tab (companions.handoff_line). Per language;
# English when unknown. Generic on purpose: "our astrologer" is AstroTamil's own line, not ours.
# Same text as frontend characterForm.GENERIC_HANDOFF (the box's placeholder): change both.
HANDOFF_LINES = {
    "ta-en": "Idharku engal team-idam ketpadhu nalladhu.",
    "ta": "இதற்கு எங்கள் குழுவிடம் கேட்பது நல்லது.",
    "en": "Our team can help you with this better.",
}


class CompanionError(Exception):
    """Base for the errors reply() raises on purpose."""


class CompanionNotFound(CompanionError):
    pass


class CompanionPaused(CompanionError):
    pass


class CompanionNotLive(CompanionError):
    """A draft character, reached through the public chat API. Only live characters talk to end users;
    the owner tests drafts with the dashboard's test chat."""


class CompanionBusy(CompanionError):
    """Every load slot stayed taken for SLOT_WAIT_SECONDS. Callers answer 503 'try again'."""


class CompanionMisconfigured(CompanionError):
    """The tenant hasn't set an AI model or its API key."""


class ReleaseBNotAvailable(CompanionMisconfigured):
    """An agent with Release B settings that Release B cannot run here (runtime off, client not approved,
    settings blocked, or a Playground override Release B does not support). It never falls back to a legacy
    engine; callers answer it like any misconfigured character."""


def _sticky_note_mode(tenant_id: str, companion: dict, person: dict | None, rb_eff, service=None) -> str:
    """How this turn may use the sticky note (chat_facts), Prem 24 Dec (consent deleted the same day):
    "on"          memory runs: the note is shown to the AI and updated.
    "safety_only" memory switched off by the business (legacy level 1, Release B memory off, or Release B
                  memory not running here) or by Anril's emergency switch: past facts still guard the reply in
                  code (a married person gets no marriage-timing window), but the AI is not shown them and
                  nothing is written. Nothing stored is ever deleted here.
    The person cannot switch memory off from the chat; only these switches can."""
    from app.companion.lifecycle.runtime_router import emergency_memory_off_enabled
    if person is None or emergency_memory_off_enabled():
        return "safety_only"
    if rb_eff is not None:
        if service is None:
            return "safety_only"
        from app.companion.release_b_engines.contract import Owner
        owner = Owner(tenant_id, rb_eff.agent_id, person["id"], "")
        return "on" if service.memory_allowed(rb_eff, owner) is None else "safety_only"
    return "on" if (companion.get("memory_level") or 1) >= 2 else "safety_only"


def _release_b_effective(tenant_id: str, companion: dict, end_user_id: str | None, model: str | None):
    """The agent's Release B settings, None for a legacy agent; raises ReleaseBNotAvailable otherwise.
    A Playground test turn gets the settings saved for its test setup instead: its own models, memory
    store and spending rows. The character itself must be on the new memory system."""
    test_id = playground.test_agent_id()
    try:
        eff = release_b_runtime.get_active_effective(tenant_id, companion, end_user_id=end_user_id)
        if test_id is not None:
            if (eff is None or not playground_ids.is_test_agent_id(test_id)
                    or not test_id.startswith(playground_ids.test_agent_prefix(companion["id"]))):
                raise ReleaseBNotAvailable("test_setup_not_usable")
            eff = release_b_runtime.get_active_effective(tenant_id, {**companion, "id": test_id},
                                                         end_user_id=end_user_id)
            if eff is None:
                raise ReleaseBNotAvailable("test_setup_not_usable")
    except release_b_runtime.ReleaseBUnavailableError as exc:
        raise ReleaseBNotAvailable(exc.reason) from exc
    if eff is None:
        return None
    ov = playground.current()
    if (model and model != eff.reply_model_id) or (ov is not None and ov.mode == "agentic"):
        # The Playground's model picker and agentic mode call models outside the gateway's budget.
        raise ReleaseBNotAvailable("playground_override_not_supported")
    playground.answered_by(eff.reply_model_id)   # until a model call says otherwise
    return eff


class TurnExpired(CompanionError):
    """Unknown, expired, already-continued or another tenant's turn_id."""


# One semaphore per event loop (tests run many loops; production runs one).
_SLOTS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = weakref.WeakKeyDictionary()


def _max_concurrent() -> int:
    try:
        return max(1, int(os.getenv("COMPANION_MAX_CONCURRENT", "4")))
    except ValueError:
        return 4


def _slots() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    sem = _SLOTS.get(loop)
    if sem is None:
        sem = _SLOTS[loop] = asyncio.Semaphore(_max_concurrent())
    return sem


def fallback_line(language: str | None) -> str:
    return FALLBACK_LINES.get(language or "", FALLBACK_LINES["en"])


def handoff_line(companion: dict) -> str:
    """The business's own line, else the generic one in the character's language.
    {"handoff_line": "இதற்கு நம் ஜோதிடரிடம் கேட்பது நல்லது."} -> that line;
    {"language": "ta"} -> "இதற்கு எங்கள் குழுவிடம் கேட்பது நல்லது." """
    own = (companion.get("handoff_line") or "").strip()
    return own or HANDOFF_LINES.get(line_language(companion) or "", HANDOFF_LINES["en"])


def line_language(companion: dict) -> str | None:
    """The code for the fixed lines: the app's reply_language for this reply, else the character's."""
    return companion.get("reply_language_code") or companion.get("language")


def character_model(companion: dict | None) -> str:
    """The model this character replies with (companions.model). Missing, or a model since removed
    from the list, is the default, so a reply never fails over a stale value."""
    return ai_reply.reply_model_or_default((companion or {}).get("model"))


def _steady(companion: dict, message: str, kb: KbResult | None) -> None:
    """A when or yes/no question about the chart gets PREDICTION_TEMPERATURE for this reply (its redo too)."""
    if window_kind(companion, message, is_small_talk(kb)):
        _TEMPERATURE.set(PREDICTION_TEMPERATURE)


def is_small_talk(kb: KbResult | None) -> bool:
    """True when the question step said no file is needed ("வணக்கம்", "thanks"). Unknown (no search ran) is
    not small talk, so a real question is never sent to the cheap model by mistake."""
    return kb is not None and not kb.needs_docs


def _model_kw(companion: dict, model: str | None, kb: KbResult | None = None) -> dict:
    """The model keywords for ai_reply. model = the Playground's pick: exactly that model, no fallback
    (a test of one model must not be answered by the other). None = the character's own model, with
    the usual one retry on the other model when Google struggles. Small talk goes to the character's
    small_talk_model when one is set (and still offered).
    Example: Jothidar on 3.8 Flash, small talk on 3.5 Flash Lite: "வணக்கம்" -> 3.5 Flash Lite;
    "வெளிநாட்டு வேலை கிடைக்குமா?" -> {"model": "google/gemini-3.8-flash", "fallback": True}."""
    if model:
        return {"model": model}
    small = (companion or {}).get("small_talk_model")
    if small in ai_reply.REPLY_MODELS and is_small_talk(kb):
        return {"model": small, "fallback": True}
    return {"model": character_model(companion), "fallback": True}


# Backup call: Google sometimes sits on one reply for 15 s or more while the next identical call takes 1.5 s.
# After HEDGE_AFTER_SECONDS with no answer, the SAME call (same prompt, model, settings) goes out once more
# and the first one back with text is used; the other is dropped. At most MAX_BACKUPS backups are out at
# once across this server, so a Google slowdown does not double every call while it lasts.
HEDGE_AFTER_SECONDS = 6.0
MAX_BACKUPS = 2
_backups_out = 0


async def _chat(companion: dict, tenant_id: str, prompt: list[dict], model: str | None,
                kb: KbResult | None) -> str | None:
    """ai_reply._llm_chat for one reply, with the backup call above. Raises what _llm_chat raises when
    every call failed. Example: call 1 has not answered at 6 s -> call 2 goes out, answers at 7.4 s ->
    call 2's text is used, call 1 is cancelled."""
    global _backups_out
    if rb_session := companion.get("_release_b"):
        return await rb_session.chat(prompt, max_tokens=_max_tokens(companion), temperature=_TEMPERATURE.get())
    if session := companion.get("_pilot"):
        return await session.chat(prompt)

    def call():
        task = asyncio.create_task(ai_reply._llm_chat(
            prompt, max_tokens=_max_tokens(companion), tenant_id=tenant_id, purpose=LLM_PURPOSE,
            temperature=_TEMPERATURE.get(), **_model_kw(companion, model, kb)))
        task.add_done_callback(lambda t: t.cancelled() or t.exception())   # a dropped call's error is not logged as lost
        return task

    first = call()
    try:
        done, _ = await asyncio.wait({first}, timeout=HEDGE_AFTER_SECONDS)
    except asyncio.CancelledError:   # the reply itself was cancelled: don't leave the call running
        first.cancel()
        raise
    if done or _backups_out >= MAX_BACKUPS:
        return await first
    _backups_out += 1
    calls = [first, call()]
    try:
        pending, empty, error = set(calls), None, None
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if task.exception() is not None:
                    error = task.exception()
                elif (task.result() or "").strip():
                    logger.info("companion %s: backup call sent, call %d answered first",
                                companion["id"], calls.index(task) + 1)
                    return task.result()
                else:
                    empty = task.result()   # no text: wait for the other call before settling for this
        if empty is not None or error is None:
            return empty
        raise error
    finally:
        _backups_out -= 1
        for task in calls:
            task.cancel()   # no-op for a finished call


@request_diagnostics.async_stage("agent_lookup")
async def _live_companion(tenant_id: str, companion_id: str, require_live: bool = False,
                          model: str | None = None) -> tuple[dict, str]:
    """The character, checked usable, plus the LLM provider name (of the Playground's picked model,
    else the character's own)."""
    companion = await store.get_companion(tenant_id, companion_id)
    if not companion:
        raise CompanionNotFound(companion_id)
    # An archived character is silent even if a racing PATCH left its status as live.
    if companion.get("status") == "paused" or companion.get("archived_at"):
        raise CompanionPaused(companion_id)
    if require_live and companion.get("status") != "live":
        raise CompanionNotLive(companion_id)
    rb_eff = _release_b_effective(tenant_id, companion, None, model)
    if rb_eff is not None:
        try:
            release_b_runtime.get_runtime().ensure_dispatch_allowed(rb_eff)
        except release_b_runtime.ReleaseBDispatchBlockedError as exc:
            raise ReleaseBNotAvailable(",".join(exc.reasons) if getattr(exc, "reasons", None) else "blocked") from exc
        return companion, release_b_runtime._route_to_provider_name(rb_eff.reply_route)
    try:
        provider, _ = await asyncio.to_thread(ai_reply._provider_for, tenant_id, model or character_model(companion))
    except RuntimeError as exc:
        raise CompanionMisconfigured(str(exc)) from exc
    return companion, provider


@request_diagnostics.async_stage("slot_wait")
async def _take_slot(companion_id: str) -> asyncio.Semaphore:
    sem = _slots()
    try:
        await asyncio.wait_for(sem.acquire(), SLOT_WAIT_SECONDS)
    except TimeoutError as exc:
        logger.warning("companion %s: busy, no load slot within %ss", companion_id, SLOT_WAIT_SECONDS)
        raise CompanionBusy(companion_id) from exc
    return sem


async def reply(
    companion_id: str, tenant_id: str, external_user_id: str, message: str,
    *, display_name: str | None = None, tools: list[AppTool] | None = None, require_live: bool = False,
    model: str | None = None, use_memory: bool = True, timezone_name: str | None = None,
    app_data: str | None = None, profile_name: str | None = None, reply_format: ReplyFormat | None = None,
    reply_language: str | None = None,
) -> CompanionReply:
    """model and use_memory are for the dashboard Playground only; the public API never sets them.
    use_memory=False is the "Compare" reply: no remembered facts, no chat history, no tools,
    nothing saved. It shows how the character answers a stranger.
    timezone_name: the person's IANA zone from their app (validated by the API), saved on the person.
    app_data: what the app knows about this person, sent with this message (models.app_data_text). It goes
    into this reply's prompt only; it is never saved (a paused tool turn keeps its prompt for 2 minutes).
    profile_name: whose profile this person row is about (e.g. "Karthik" for the chart in app_data); saved on
    the person like display_name, and both go into the prompt's WHO line (prompt.who_block).
    reply_format: the app wants bubbles, chips, a button and a tag (reply_format.py); None = text only, as before.
    reply_language: the language the app wants this reply in ("en", "English"); None = the character's own."""
    tools = tools or []
    app_tools.validate_tools(tools)
    trace.start()
    companion, provider = await _live_companion(tenant_id, companion_id, require_live, model)
    companion = with_reply_language(companion, reply_language)
    if not use_memory and release_b_runtime.owns_agent(tenant_id, companion):
        raise ReleaseBNotAvailable("compare_not_supported")   # its model call would skip the budget
    sem = await _take_slot(companion_id)
    names_token, verdict_token, heat_token = _DROP_NAMES.set(()), _VERDICT.set(None), _TEMPERATURE.set(LLM_TEMPERATURE)
    today_token, earlier_token, greet_token = _TODAY.set(None), _EARLIER_REPLIES.set(()), _DROP_GREETING.set(False)
    previous_token, known_token = _PREVIOUS_MESSAGE.set(None), _KNOWN_TEXT.set(None)
    said_token = _SAID_TEXT.set(None)
    facts_token, sensitive_token, clash_token = _FACTS.set(None), _SENSITIVE.set(None), _CLASH.set(None)
    save_token = _FACTS_SAVE.set(False)
    try:
        if not use_memory:
            return await _reply_without_memory(companion, tenant_id, message, model, app_data,
                                               who_block(display_name, profile_name), reply_format=reply_format)
        with memory_lab.chat(tenant_id, external_user_id), _aux_booking(tenant_id, companion):
            return await _reply(companion, provider, tenant_id, external_user_id, message, display_name, tools,
                            model, timezone_name, app_data, profile_name, reply_format)
    finally:
        _DROP_NAMES.reset(names_token)
        _DROP_GREETING.reset(greet_token)
        _VERDICT.reset(verdict_token)
        _TEMPERATURE.reset(heat_token)
        _TODAY.reset(today_token)
        _FACTS.reset(facts_token)
        _FACTS_SAVE.reset(save_token)
        _SENSITIVE.reset(sensitive_token)
        _CLASH.reset(clash_token)
        _EARLIER_REPLIES.reset(earlier_token)
        _PREVIOUS_MESSAGE.reset(previous_token)
        _KNOWN_TEXT.reset(known_token)
        _SAID_TEXT.reset(said_token)
        sem.release()


async def continue_reply(turn_id: str, tenant_id: str, results: list[ToolResult], *,
                         external_user_id: str | None = None, require_live: bool = False) -> CompanionReply:
    """Finishes a turn paused for app-run tools. The turn is consumed: a turn_id works once.
    The load slot is taken first, so a busy moment doesn't use up the turn.
    external_user_id (public API): the turn must belong to this person, else TurnExpired."""
    trace.start()   # a resumed turn starts a fresh trace: its first half's memory numbers are not kept
    sem = await _take_slot(f"turn {turn_id}")
    test_token = None
    try:
        with request_diagnostics.stage("setup"):
            turn = await store.take_pending_turn(tenant_id, turn_id)
            if not turn:
                raise TurnExpired(turn_id)
            state = turn["messages"]
            model = state.get("model")   # set only by a Playground turn (owner-test person)
            if state.get("test_agent_id"):   # a test setup's turn resumes on that setup (checked again below)
                test_token = playground.enter(playground.Overrides(test_agent_id=state["test_agent_id"]))
            companion, provider = await _live_companion(tenant_id, turn["companion_id"], require_live, model)
            request_diagnostics.bind_companion(companion["id"])
            companion = with_reply_language(companion, state.get("reply_language"))
            conversation = await store.get_conversation(tenant_id, turn["conversation_id"])
            if not conversation:
                raise TurnExpired(turn_id)
            if external_user_id is not None:
                person = await store.find_end_user(tenant_id, external_user_id)
                if not person or person["id"] != conversation.get("end_user_id"):
                    raise TurnExpired(turn_id)
            rb_eff = _release_b_effective(tenant_id, companion, conversation["end_user_id"], model)
            if rb_eff is not None:   # a resumed tool turn still answers, and remembers, through Release B
                companion = dict(companion, _release_b=release_b_runtime.get_runtime().create_turn_session(
                    tenant_id=tenant_id, companion=companion, conversation=conversation,
                    end_user_id=conversation["end_user_id"], message=state.get("user_message") or "",
                    observation_at=(datetime.fromtimestamp(state["said_at"], timezone.utc) if state.get("said_at")
                                    else datetime.now(timezone.utc)),
                    timezone_name=state.get("said_zone") or memory_card.zone_for(companion).key,
                    effective=rb_eff))
                provider = release_b_runtime._route_to_provider_name(rb_eff.reply_route)
            elif not model and playground.current() is None:
                selected = pilot.select(tenant_id, companion, conversation["end_user_id"])
                if bool(selected) != ("pilot_started" in state):
                    raise TurnExpired(turn_id)
                if selected:
                    if (state.get("pilot_public") is not selected.public
                            or state.get("pilot_chart") is not selected.chart):
                        raise TurnExpired(turn_id)
                    selected.started = state["pilot_started"]
                    selected.history = tuple(state.get("pilot_history", []))
                    if not await selected.current():
                        raise TurnExpired(turn_id)
                    companion = dict(companion, _pilot=selected)
                    provider = "openrouter"
            native = None if rb_eff is not None else native_binding.for_conversation(tenant_id, companion, conversation)
            if state.get("native_scope") != (native.identity.idempotency_key(conversation["id"]) if native else None):
                raise TurnExpired(turn_id)
            _SAID_AT.set(state.get("said_at"))
            _SAID_ON.set(state.get("said_on"))
            tools = [AppTool(**t) for t in turn.get("tools") or []]
            extra, log = app_tools.round_messages(
                provider, state.get("assistant_text") or "", state["calls"], results, {t.name for t in tools})
            # a paused turn from before 9 Dec may still hold "clarify": ignored. Set here, reset in the finally below.
            clash_token = _CLASH.set(chat_facts.Clash(**state["clash"]) if state.get("clash") else None)
            sensitive_token = _SENSITIVE.set(state.get("sensitive"))
        try:
            with memory_lab.resumed(tenant_id, state.get("lab_origin")), (
                    _aux_booking(tenant_id, companion) if rb_eff is not None else contextlib.nullcontext()):
                memory_lab.bind_turn(tenant_id, companion, conversation, native)
                return await _run_rounds(
                    companion, provider, tenant_id, conversation, state["user_message"],
                    state["prompt"] + extra, tools, int(turn["round"]) + 1, state.get("tool_log", []) + log,
                    time.monotonic(), model=model, kb=KbResult.from_json(state.get("kb")),
                    reply_format=(ReplyFormat(**state["reply_format"]).with_asked(state.get("asked") or [])
                                  if state.get("reply_format") else None),
                    app_data=state.get("app_data"),
                    distress=bool(state.get("distress")),
                    no_window=bool(state.get("no_window")),
                )
        finally:
            _CLASH.reset(clash_token)
            _SENSITIVE.reset(sensitive_token)
    finally:
        if test_token is not None:
            playground.leave(test_token)
        sem.release()


@request_diagnostics.async_stage("knowledge_retrieval")
async def _knowledge(tenant_id: str, companion: dict, message: str, history: list[dict],
                     rewrite=None) -> KbResult | None:
    """The passages this character's collection holds for the message. None: the character has no
    collection, so nothing is searched and the reply carries no label. A search that breaks never
    breaks the reply: it comes back as "nothing found"."""
    collection_id = companion.get("knowledge_collection_id")
    if not collection_id:
        return None
    try:
        opts = {}
        if companion.get("full_main_resource"):
            opts["full_main"] = True   # only when switched on
        if companion.get("topic_rules") and companion.get("kb_judge_off"):
            opts["skip_judge"] = True
        if _code_reading(companion, message):
            opts["reading"] = True
        return await kb_search.search(tenant_id, collection_id, message, history, companion_id=companion["id"],
                                      rewrite=rewrite, **opts)
    except Exception as exc:
        logger.warning("companion %s: knowledge search failed (%s)", companion["id"], type(exc).__name__)
        return KbResult(failed=True)


def _code_reading(companion: dict, message: str | None) -> bool:
    """True when code's own word checks know the message asks for a reading, so the rewrite's "no books needed"
    must not turn it into small talk (eval 8 Dec: "பெற்றோர் உடல்நலம் எப்படி?" was small talk 5 of 5 times and lost
    the close-family line). Narrow on purpose: a close-family question, or a when / yes-no question that names a life
    topic. Either half alone is not enough: "நல்லா இருக்கீங்களா?" is a yes/no question and "Nandri, en velai
    kidaichiduchu" names a topic, and both are small talk.
    _code_reading(jothidar, "பெற்றோர் உடல்நலம் எப்படி?") -> True; "Velai kidaikuma?" -> True; "நன்றி" -> False."""
    return bool(companion.get("chart_guard") and message
                and (astrology.family_member(message)
                     or (window_kind(companion, message) and chip_repeats.topics(message))))


def _new_memory_engine(companion: dict) -> bool:
    """A character on a new memory engine (memory_engine "mem0_oss" and later ones), not the card. Used where no
    conversation is bound, such as the stateless "Without memory" reply."""
    return (companion.get("memory_engine") or "card") != "card"


def _clock_block(now: datetime, zone_key: str, today: date, *, new_memory: bool) -> str:
    """The prompt's [TODAY] section. New-memory characters (Mem0 host, memory pilot; Release B brings its own)
    always get the live clock. A card character gets it only with ANRIL_REPLY_CLOCK_ENABLED on; off (the
    production default) it keeps origin/main's one-line date: today_block(26 Dec 2026) ->
    "[TODAY]\nToday is Saturday, 26 December 2026. Any date or period you mention is counted from today." """
    if new_memory or clock_enabled():
        return reply_clock(now, zone_key)
    return today_block(today)


def _keeps_card(companion: dict) -> bool:
    """The customer card (chat_facts: married, children, work, city): every chart-guard character, and any other
    character whose business switched it on (companions.fact_card, Prem 24 Dec; off by default)."""
    return bool(companion.get("chart_guard") or companion.get("fact_card"))


def _shared_rewrite(tenant_id: str, companion: dict, memory, message: str, history: list[dict],
                    with_kb: bool):
    """ONE rewrite call per reply, started here and read by both searches (kb/rewrite.py). None when
    nobody needs it: a Level 1 character with no files, or the Playground's rewrite switch is off.
    Example: Priya -> Guru "amma surgery epdi pochu": one flash-lite call gives the English and the
    Tamil-script question; the file search and the memory search both use that same answer."""
    ov = playground.current()
    if ov is not None and not ov.rewrite:
        return None
    memory_searches = getattr(memory, "searches", False) and (
        ov is None or (ov.mode == "auto" and ov.sources != "knowledge"))   # same test as MemoryCard.context_for
    wanted = (with_kb and companion.get("knowledge_collection_id")) or memory_searches or _keeps_card(companion)
    return asyncio.ensure_future(kb_rewrite.rewrite(tenant_id, message, history)) if wanted else None


@request_diagnostics.async_stage("memory_retrieval")
async def _memory(provider, tenant_id: str, companion: dict, person: dict, message: str, rewrite=None) -> str:
    companion_id = companion["id"]
    try:
        return await provider.context_for(tenant_id, companion_id, person["id"], message,
                                          companion=companion, person=person, rewrite=rewrite) or ""
    except Exception as exc:
        if getattr(provider, "strict_lookup", False) is True:
            raise
        request_diagnostics.failed("memory_retrieval")
        logger.warning("companion %s: memory lookup failed (%s)", companion_id, type(exc).__name__)
        return ""


async def _reply_without_memory(companion: dict, tenant_id: str, message: str,
                                model: str | None, app_data: str | None = None,
                                who: str | None = None, reply_format: ReplyFormat | None = None,
                                today: date | None = None) -> CompanionReply:
    """One stateless reply: books only, no facts, no history, and no DB write at all (no person,
    no conversation), so it can run beside the normal reply without racing it. The app's data still
    comes along: it is what the app sends, not what the character remembers.
    today: a fixed date for an eval whose saved chart belongs to that day (its "Current Bhukti" ends on a
    real date); None = the character's own today, as live."""
    started = time.monotonic()
    now = datetime.now(timezone.utc)
    zone = memory_card.zone_for(companion)
    _TODAY.set(today or memory_card.local_today(now, zone))
    clock = (_clock_block(now, zone.key, memory_card.local_today(now, zone), new_memory=_new_memory_engine(companion))
             if today is None else None)
    kb = await _knowledge(tenant_id, companion, message, [])
    mood = companion.get("default_mood") or "calm"
    prompt = _build(companion, mood, kb, "", [], message, today, app_data=app_data, who=who, clock=clock,
                            reply_format=reply_format, topics=chip_repeats.topics(message),
                            record=_rulebook_text(companion, message, app_data) or None)
    _steady(companion, message, kb)
    _prefetch_asked(tenant_id, reply_format, message, companion)
    distress = crisis.is_distress(message)
    raw, chart_failed = None, False
    if _off_topic(companion, message, distress):   # code's line, no model call (as live)
        raw = f"[mood: {mood}] [used: talk] [tag: off_topic] {astrology.off_topic_line(line_language(companion))}"
    else:
        try:
            raw = await _chat(companion, tenant_id, prompt, model, kb)
        except Exception as exc:
            logger.warning("companion %s: LLM call failed without memory (%s)", companion["id"], type(exc).__name__)
            playground.problem(ai_reply.describe_llm_error(exc))
        raw, chart_failed = await _chart_guard(companion, tenant_id, prompt, raw, app_data, kb, mood, model,
                                               reply_format, user_message=message)
        raw = _window_rules(raw, companion, message, app_data, kb, None)   # the same window rules as a live reply
        raw = _ensure_remedy(raw, companion, message, kb, distress)
        raw = _ensure_doctor(raw, companion, message, distress)
    text, new_mood, basis, sources = _read_reply(raw, mood, kb, companion, reply_format, chart_failed)
    text = _no_chart_talk(text, companion, kb, message, distress)
    if companion.get("chart_guard"):
        text = _finish_wording(text, app_data, message)
    text = _family_opening(text, companion, message, app_data, basis, _off_topic(companion, message, distress),
                           distress, reply_format, kb)
    if distress:   # the same helpline guarantee and crisis shape as a live reply, so the eval sees them
        text, _ = _helpline(text, companion)
    elif _friend_guard_on(companion):
        text = _friend_finish(text, companion, message)
    text, shape = await _shaped(tenant_id, text, raw, basis, kb, companion, reply_format, message)
    text, shape = _date_periods(text, shape, companion, app_data, message)
    if companion.get("chart_guard"):   # the verdict word alone, the period on the next line (AstroTamil 9 Dec)
        text, shape = _each_bubble(text, shape, split_verdict)
    if distress:
        text, shape = _crisis_shape(text, shape, companion)
    logger.info("companion %s: reply without memory done (total %dms)", companion["id"],
                int((time.monotonic() - started) * 1000))
    return CompanionReply(status="done", text=text, mood=new_mood, basis=_shown_basis(basis, companion),
                          sources=sources, **shape)


def _safety_note(person: dict | None, now: datetime) -> str:
    """Format an active crisis lock timestamp for the CHAT RECORD block, else ''.
    Example: {'crisis_until': '2026-12-08T21:02:00+00:00'} -> 'crisis lock until 2026-12-08 21:02'."""
    if not crisis.is_locked(person, now):
        return ""
    raw = (person or {}).get("crisis_until") or ""
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return f"crisis lock until {dt.astimezone(timezone.utc):%Y-%m-%d %H:%M}"
    except ValueError:
        return ""


def _said_at(started: float) -> float:
    return _SAID_AT.get() or time.time() - (time.monotonic() - started)


async def _reply(companion: dict, provider: str, tenant_id: str, external_user_id: str, message: str,
                 display_name: str | None, tools: list[AppTool], model: str | None = None,
                 timezone_name: str | None = None, app_data: str | None = None,
                 profile_name: str | None = None, reply_format: ReplyFormat | None = None) -> CompanionReply:
    started = time.monotonic()
    _SAID_AT.set(None)
    _SAID_ON.set(None)
    companion_id = companion["id"]
    with request_diagnostics.stage("setup"):
        person = await store.find_or_create_end_user(tenant_id, external_user_id, display_name, timezone_name,
                                                     profile_name=profile_name)
        who = who_block(person.get("display_name"), person.get("profile_name"))   # the saved names, not just this message's
        session = None
        if not model and playground.current() is None:
            session = pilot.select(tenant_id, companion, person["id"])
        if session:
            companion = dict(companion, _pilot=session)
            provider = "openrouter"

        # History is read before this message is saved, so the prompt doesn't carry it twice. It is read
        # first because the book search needs it: "and what about Rahu?" only makes sense with the turn before.
        # The conversation and the history need only the person, not each other, so they are read together.
        # The questions this person asked this week come along too, so no chip repeats one (chip_repeats.py);
        # their meaning is looked up while the model writes.
        conversation, history, reply_format = await asyncio.gather(
            store.open_conversation(tenant_id, companion_id, person["id"], companion.get("default_mood") or "calm"),
            store.recent_messages(tenant_id, companion_id, person["id"],
                                  limit=companion.get("history_messages") or HISTORY_LIMIT,
                                  after=person.get("chat_read_after")),
            _with_asked(reply_format, tenant_id, companion_id, person))
        reply_now = datetime.now(timezone.utc)
        zone = memory_card.zone_for(companion, person.get("timezone"))
        rb_eff = _release_b_effective(tenant_id, companion, person["id"], model)
        rb_rt = release_b_runtime.get_runtime() if rb_eff is not None else None
        rb_session = None
        if rb_rt is not None and rb_eff is not None:
            rb_session = rb_rt.create_turn_session(
                tenant_id=tenant_id,
                companion=companion,
                conversation=conversation,
                end_user_id=person["id"],
                message=message,
                observation_at=reply_now,
                timezone_name=zone.key,
                effective=rb_eff,
            )
            companion = dict(companion, _release_b=rb_session)
            provider = release_b_runtime._route_to_provider_name(rb_eff.reply_route)
        native = None if rb_session else native_binding.for_conversation(tenant_id, companion, conversation)
        memory_lab.bind_turn(tenant_id, companion, conversation, native)
        memory_lab.reply_event("incoming_message", "passed")
        memory = rb_session or native or session or _provider(companion)
        if session:
            session.history = tuple(history)
    _prefetch_asked(tenant_id, reply_format, message, companion)
    today = memory_card.local_today(reply_now, zone)
    clock = rb_session.reply_clock if rb_session is not None else _clock_block(
        reply_now, zone.key, today, new_memory=native is not None or session is not None)
    _TODAY.set(today)
    _SAID_ON.set(today.isoformat())
    _EARLIER_REPLIES.set(tuple(m.get("content") or "" for m in history if m.get("role") == "assistant"))
    _PREVIOUS_MESSAGE.set(next((m.get("content") for m in reversed(history) if m.get("role") == "user"), None))
    if name_once.answered_today(history, zone, today):   # the name opened today's first reply
        _DROP_NAMES.set(tuple(n for n in (person.get("profile_name"), person.get("display_name")) if n))
        _DROP_GREETING.set(not name_once.is_greeting(message))
    ov = playground.current()   # None on the live path
    agentic = ov is not None and ov.mode == "agentic"
    with_kb = ov is None or (not agentic and ov.sources != "memories")
    rewrite = _shared_rewrite(tenant_id, companion, memory, message, history, with_kb)
    rw = None
    try:
        kb, memory_context, slot = await asyncio.gather(
            _knowledge(tenant_id, companion, message, history, rewrite) if with_kb else _no_kb(),
            _memory(memory, tenant_id, companion, person, message, rewrite),
            # read while the search runs; the agentic Playground path never uses it
            _no_kb() if agentic else verdicts.find(tenant_id, companion, person, message, app_data),
        )
        if _keeps_card(companion) and rewrite is not None:
            rw = await kb_rewrite.settled(rewrite)
    finally:
        if rewrite is not None and not rewrite.done():   # memory gave up waiting and nobody else needs it
            rewrite.cancel()
    if kb and kb.failed:
        request_diagnostics.failed("knowledge_retrieval")
    _aux_refused_stop(companion)
    # The message is saved in _finish, together with the reply, and only when the reply worked: a failed
    # turn leaves no "sorry" line in the history for the next prompt or the memory step to read.

    now = datetime.now(timezone.utc)
    note = _sticky_note_mode(tenant_id, companion, person, rb_eff, rb_rt.memory_service if rb_rt else None)
    stored = dict(person.get("chat_facts") or {}) if person is not None else {}
    facts_record = stored if note == "on" else {}   # what the AI is shown: nothing past when memory is off
    facts_before = stored   # code's safety checks always read past facts; merge copies, so this
    safety_record = stored  # message's own facts can't explain them away
    facts_dirty = False
    clash: chat_facts.Clash | None = None
    if _keeps_card(companion) and rw is not None and person is not None:
        # the quotes are the person's own words: birth details are cut before they are saved or shown (birth_guard)
        kept = (chat_facts.keep(f, message) for f in chat_facts.parse_facts(rw.life_facts))
        found = [dataclasses.replace(f, quote=strip_birth_text(f.quote) or "") for f in kept if f is not None]
        if note != "on":   # memory off: never saved. Shown: this message only. Code's checks: past + this message
            facts_record = chat_facts.merge({}, found, now)[0]
            safety_record = chat_facts.merge(stored, found, now)[0]
        elif found or any(k in facts_record for k in ("open_conflict", "assumed_note")):   # pre-9 Dec rows clean up
            merged_facts, clash = chat_facts.merge(facts_record, found, now)
            facts_dirty = merged_facts != facts_record   # no write when the message changed nothing
            facts_record = merged_facts

    if note == "on":
        safety_record = facts_record
    if clash is not None and (facts_record.get(clash.fact) or {}).get("value") == clash.new:
        # the old value lost: verdicts rested on it
        withdraw_topics = (["marriage"] if clash.fact == "marital_status"
                           else ["children"] if clash.fact == "children" else [])
        if withdraw_topics and playground.current() is None and person is not None:
            await store.withdraw_verdicts(tenant_id, companion_id, person["id"], withdraw_topics)
        if slot is not None and any(t in slot.topic for t in withdraw_topics):
            slot = None

    mood = _mood(conversation, companion)
    distress = crisis.is_distress(message)
    if distress:
        if playground.current() is None:
            await store.set_crisis_until(tenant_id, person["id"], crisis.lock_until(now))
    elif crisis.is_abuse(message):   # violence at home: code's safety line only (AstroTamil 10 Dec, point 1)
        if facts_dirty and playground.current() is None and person is not None:
            await store.set_chat_facts(tenant_id, person["id"], facts_record)
        _VERDICT.set(None)
        return await _finish(
            companion, tenant_id, conversation, message,
            f"[mood: {mood}] [used: talk] [tag: ask_back] {_abuse_line(companion, person, message, app_data)}",
            [], started, 0, kb, reply_format,
            code_note="abuse at home: code's safety line only; no reading, no AI reply",
        )
    elif crisis.is_locked(person, now) and not is_small_talk(kb) and not _friend_guard_on(companion):
        if facts_dirty and playground.current() is None:
            await store.set_chat_facts(tenant_id, person["id"], facts_record)
        _VERDICT.set(None)
        return await _finish(
            companion, tenant_id, conversation, message,
            f"[mood: {mood}] [used: talk] [tag: ask_back] {crisis.hold_line(line_language(companion))}",
            [], started, 0, kb, reply_format,
            code_note="crisis hold: distress words earlier in this chat; no prediction until the lock ends",
        )

    if (not distress and companion.get("chart_guard") and astrology.is_porutham(message)
            and not astrology.has_partner_chart(app_data) and not is_small_talk(kb)):
        if facts_dirty and playground.current() is None and person is not None:
            await store.set_chat_facts(tenant_id, person["id"], facts_record)
        _VERDICT.set(None)
        return await _finish(
            companion, tenant_id, conversation, message,
            f"[mood: {mood}] [used: talk] [tag: need_details] {astrology.no_partner_line(line_language(companion))}",
            [], started, 0, kb, reply_format,
            code_note="porutham: no partner chart in APP DATA; no poruthams given",
        )

    if _off_topic(companion, message, distress):
        if facts_dirty and playground.current() is None and person is not None:
            await store.set_chat_facts(tenant_id, person["id"], facts_record)
        _VERDICT.set(None)
        return await _finish(
            companion, tenant_id, conversation, message,
            f"[mood: {mood}] [used: talk] [tag: off_topic] {astrology.off_topic_line(line_language(companion))}",
            [], started, 0, kb, reply_format,
            code_note="off-topic: a daily prediction or lucky number; one polite line, no reading",
        )

    sensitive = (astrology.sensitive_kind(message, facts_before)
                 if companion.get("chart_guard") and not distress else None)
    _SENSITIVE.set(sensitive)
    if distress:   # a crisis reply keeps its own care shape: no clash bubble on top
        clash = None
    _CLASH.set(clash)

    married_marriage_when = (
        companion.get("chart_guard")
        and (safety_record.get("marital_status") or {}).get("value") == "married"
        and chip_repeats.topics(message) == {"marriage"}   # "married 5 years, job eppo?" keeps its job window
        and "when" in chip_repeats.kinds(message)
    )
    no_window = bool(married_marriage_when) or sensitive is not None
    if no_window:
        slot = None

    charts = ("own chart only (no partner chart)"
              if companion.get("chart_guard") and app_data and not chart_check.parse_app_data(app_data).empty()
              else None)
    safety = _safety_note(person, now)
    verdict_rows = (await store.person_verdicts(tenant_id, companion_id, person["id"],
                                                after=person.get("chat_read_after"))
                    if companion.get("chart_guard") and person is not None else [])
    bot_said = [f'{v["topic"]} → "{v["line"]}"' for v in verdict_rows]
    last_assistant = next((m for m in reversed(history) if m.get("role") == "assistant"), None)
    code = last_assistant.get("code_note") if last_assistant else None
    if companion.get("chart_guard"):
        record = strip_birth_text(chat_facts.record_block(facts_record, charts=charts, safety=safety, bot_said=bot_said,
                                                          code=code, clash=clash is not None)) or None
    elif _keeps_card(companion):   # the card alone: no chart, safety, bot-said or code lines (astrology only)
        record = strip_birth_text(chat_facts.record_block(facts_record, charts=None, safety="", bot_said=[],
                                                          code=None, clash=clash is not None)) or None
    else:
        record = None   # characters without the card are unchanged
    linked_text = _rulebook_text(companion, message, app_data)
    record = "\n".join(x for x in (record, linked_text, sensitive and astrology.sensitive_note(sensitive)) if x) or None
    if facts_dirty and playground.current() is None and person is not None:
        await store.set_chat_facts(tenant_id, person["id"], facts_record)
    if person is not None:   # held for chips (read), the clash bubble and the family line
        _FACTS.set((person["id"], safety_record if note != "on" else facts_record))
        _FACTS_SAVE.set(note == "on")   # saved back only while memory runs

    msg_topics = chip_repeats.topics(message)
    if agentic:
        return await _agentic(companion, provider, tenant_id, conversation, person, message, history,
                              memory_context, mood, tools, started, model, ov, app_data, who, reply_format,
                              distress=distress, no_window=no_window, clock=clock)
    if slot is not None and slot.kind == "verdict" and is_small_talk(kb):   # build_messages gives small talk no verdict
        slot = None
    _VERDICT.set(slot)
    prompt = _build(companion, mood, kb, memory_context, history, message, clock=clock,
                            app_data=app_data, who=who, reply_format=reply_format,
                            earlier=slot.earlier if slot else None, earlier_remedy=slot.remedy if slot else None,
                            record=record, topics=msg_topics, no_window=no_window)
    _steady(companion, message, kb)
    raw_rules = [r for r in (companion.get("rules") or []) if r.strip()]
    rules_sent = (len(rule_router.select_rules(raw_rules, companion.get("rule_tags") or [], msg_topics, is_small_talk(kb)))
                  if companion.get("topic_rules") else len(raw_rules))
    prep_ms = int((time.monotonic() - started) * 1000)
    logger.info("companion %s: prompt ready (prep %dms)", companion_id, prep_ms)
    trace.note(prep_ms=prep_ms, passages=len(kb.passages) if kb else 0, kb_failed=bool(kb and kb.failed),
               kb_small_talk=is_small_talk(kb), shortcut_hit=bool(kb and kb.shortcut_hit), rules_sent=rules_sent)
    result = await _run_rounds(companion, provider, tenant_id, conversation, message, prompt, tools, 1, [], started,
                               model=model, kb=kb, reply_format=reply_format, app_data=app_data,
                               distress=distress, no_window=no_window)
    return result


def _asked_since() -> str:
    return (datetime.now(timezone.utc) - timedelta(days=ASKED_DAYS)).isoformat()


async def _with_asked(fmt: ReplyFormat | None, tenant_id: str, companion_id: str,
                      person: dict) -> ReplyFormat | None:
    """fmt carrying what this person asked this character in the last ASKED_DAYS days, so no chip repeats
    it. Unchanged when no chips can show. A failed read costs the older questions, never the reply: the
    newest message is still checked."""
    if fmt is None:   # no reply_format, no chips (with one: always 2, questions_left 0 too)
        return fmt
    try:
        questions = await store.asked_questions(tenant_id, companion_id, person["id"], since=_asked_since(),
                                                limit=ASKED_MAX, after=person.get("chat_read_after"))
    except Exception as exc:
        logger.warning("companion %s: asked-questions read failed (%s)", companion_id, type(exc).__name__)
        questions = []
    return fmt.with_asked([_clean(q) for q in questions])   # cleaned whole: with_asked joins lines and cuts


def _clean(text: str) -> str:
    """No birth details and no pasted chart: a question is embedded, so it gets the prompt's own cleaning.
    Run on the whole message, before its lines are joined (hide_pasted_chart counts chart lines)."""
    return strip_birth_text(hide_pasted_chart(text)) or ""


def _asked_texts(fmt: ReplyFormat, message: str) -> list[str]:
    """The person's questions as they are checked against chips: the past ones (cleaned in _with_asked)
    and the newest message, cleaned and cut like them."""
    newest = fmt.with_asked([_clean(message)]).asked
    return fmt.asked + newest


def _prefetch_asked(tenant_id: str, fmt: ReplyFormat | None, message: str, companion: dict | None = None) -> None:
    if fmt is not None:
        chip_repeats.prefetch(tenant_id, _asked_texts(fmt, message))


async def _shaped(tenant_id: str, text: str, raw: str | None, basis: str | None, kb: KbResult | None,
                  companion: dict, fmt: ReplyFormat | None, question: str,
                  person_id: str | None = None) -> tuple[str, dict]:
    """_shape, then the 2 chips the person sees (chip_pair.py): from the model's ideas, else down the fallback
    ladder; a failed call or a hand-off gets them too. Every reply_format reply passes here, so the final count
    check (up_to_two) is here: 2 chips, fewer only once this person has used up every candidate."""
    text, shape = _shape(text, raw, basis, kb, companion, fmt)
    if fmt is not None:
        asked = _asked_texts(fmt, question)
        language = chip_pair.chip_language(companion, question)
        held = _FACTS.get()
        chips = await chip_pair.two(tenant_id, companion, person_id, shape["chips"], asked, language,
                                    status=_chip_status(companion, held[1] if held else None),
                                    tags=chip_tags(raw or text))
        shape["chips"] = chip_pair.up_to_two(chips, language, asked)
        chip_pair.remember(tenant_id, companion["id"], person_id, shape["chips"], language)
    shape["show_astrologer_card"], shape["topic"] = _app_flags(companion, fmt, question, shape.get("tag"))
    return text, shape


def _chip_status(companion: dict, facts: dict | None) -> set[str] | None:
    """What the chat says of the person's life, for an astrology character's chips (AstroTamil 9 Dec, point 1):
    {"marital_status": {"value": "married"}} -> {"married"}; nothing known -> set() (only chips that fit anyone).
    None for every other character: its chips are not filtered."""
    return chip_audience.status_of(facts) if companion.get("chart_guard") else None


def _app_flags(companion: dict, fmt: ReplyFormat | None, question: str, tag: str | None) -> tuple[bool | None, str | None]:
    """(show_astrologer_card, topic) for an astrology character's reply_format reply, else (None, None).
    "இந்த வரன் பொருத்தமா?" -> (False, "marriage_matching"); a hand-off -> (True, ...)."""
    if fmt is None or not companion.get("chart_guard"):
        return None, None
    handoff = next((b.id for b in fmt.buttons if b.handoff), None)
    return reply_flags.astrologer_card(question, tag, handoff), reply_flags.reply_topic(question)


async def error_chips(tenant_id: str, companion_id: str, external_user_id: str, message: str,
                      reply_language: str | None = None) -> list[str]:
    """Up to 2 chips for a reply that never ran (503: busy, or no AI model set up), so the app still has some to
    show. No model call: the person's own past chips, the starter set or FLOOR, checked against what they asked
    this week. Bounded by ERROR_CHIPS_SECONDS; never raises."""
    language = chip_pair.chip_language(with_reply_language({}, reply_language), message)   # before any DB read
    asked, chips = [_clean(message)], None
    try:
        async with asyncio.timeout(ERROR_CHIPS_SECONDS):
            companion, person = await asyncio.gather(store.get_companion(tenant_id, companion_id),
                                                     store.find_end_user(tenant_id, external_user_id))
            if companion and _release_b_spend_blocked(tenant_id, companion):
                # A Release B client that is halted or has a held charge spends nothing, not even the chip
                # meaning check's embedding: the floor chips below need no call.
                companion = None
            if companion:
                companion = with_reply_language(companion, reply_language)
                language = chip_pair.chip_language(companion, message)
                fmt = await _with_asked(ReplyFormat(), tenant_id, companion_id, person) if person else ReplyFormat()
                asked = _asked_texts(fmt, message)
                with _aux_booking(tenant_id, companion):   # a Release B client's chip embedding is booked too
                    chips = await chip_pair.two(tenant_id, companion, (person or {}).get("id"), [], asked, language,
                                                may_seed=False,
                                                status=_chip_status(companion, (person or {}).get("chat_facts")))
    except Exception as exc:
        logger.warning("companion %s: error chips fell back to the floor (%s)", companion_id, type(exc).__name__)
    return chip_pair.up_to_two(chips, language, asked)


def _aux_booking(tenant_id: str, companion: dict):
    """Inside a Release B agent's turn, the knowledge search, rewrite, judge and chip calls are reserved and
    booked in that client's spending ledger (release_b_aux_spend); a legacy agent's turn is unchanged."""
    runtime = release_b_runtime.get_runtime()
    ledger = getattr(getattr(runtime, "gateway", None), "_ledger", None)
    if ledger is None or not release_b_runtime.owns_agent(tenant_id, companion):
        return contextlib.nullcontext()
    return release_b_aux_spend.turn(ledger, tenant_id, playground.test_agent_id() or str(companion["id"]))


def _aux_refused_stop(companion: dict) -> None:
    """A Release B auxiliary call the ledger refused (no budget, no checked price) or that left a held charge:
    the reply is refused too, rather than answered without the knowledge it was meant to use (and the held
    charge would refuse the reply's own reservation anyway)."""
    if companion.get("_release_b") is not None and (why := release_b_aux_spend.refused()):
        raise ReleaseBNotAvailable("auxiliary_refused:" + ",".join(sorted(set(why))))


def _release_b_spend_blocked(tenant_id: str, companion: dict) -> bool:
    runtime = release_b_runtime.get_runtime()
    if runtime is None or not release_b_runtime.owns_agent(tenant_id, companion):
        return False
    reasons = runtime.spending_block(tenant_id)
    if reasons:
        logger.warning("companion %s: error chips without model calls (%s)", companion.get("id"), ",".join(reasons))
    return bool(reasons)


async def _no_kb() -> None:
    return None


# ---- Agentic mode (Playground only) -----------------------------------------------------------
# Round 1 offers the model two search tools and nothing has been searched yet. If it calls them,
# we run the searches here (never handed to the app), rebuild the prompt with what was found, and
# round 2 is the normal reply path, so the [used: n] label and app tools work as in auto mode.
# Example: "how did it go?" -> search_memory("interview") -> "Interview at Zoho on 20 Nov" -> the
# reply asks about Zoho. "hi" -> no tool call -> round 1's text is the reply, no search at all.

_QUERY = {"type": "object", "properties": {"query": {"type": "string", "description": "What to look for, in a few words"}},
          "required": ["query"]}
SEARCH_MEMORY = AppTool(name="search_memory", parameters=_QUERY, description=(
    "Search what this person told you in earlier conversations. Use it when the answer depends on "
    "their past: what they bought, said, planned or asked before."))
SEARCH_KNOWLEDGE = AppTool(name="search_knowledge", parameters=_QUERY, description=(
    "Search your files (policies, product details, documents). Use it for factual questions your "
    "files may answer."))
AGENTIC_NOTE = (
    "\n\n[SEARCH TOOLS]\nYour files and older conversations have NOT been searched for this message yet; "
    "'none found' above only means that. Call search_knowledge for questions your files may answer and "
    "search_memory when the answer depends on what this person said before. For small talk, just reply.")


async def _agentic(companion: dict, provider: str, tenant_id: str, conversation: dict, person: dict,
                   message: str, history: list[dict], memory_context: str, mood: str, tools: list[AppTool],
                   started: float, model: str | None, ov: "playground.Overrides",
                   app_data: str | None = None, who: str | None = None,
                   reply_format: ReplyFormat | None = None, distress: bool = False,
                   no_window: bool = False, *, clock: str) -> CompanionReply:
    if companion.get("_release_b"):
        raise ReleaseBNotAvailable("playground_override_not_supported")
    offered = [t for t in (SEARCH_MEMORY, SEARCH_KNOWLEDGE)
               if ov.sources == "all" or (ov.sources == "memories") == (t is SEARCH_MEMORY)]
    if not companion.get("knowledge_collection_id"):
        offered = [t for t in offered if t is not SEARCH_KNOWLEDGE]
    msg_topics = chip_repeats.topics(message)
    if not offered:   # nothing to search (e.g. knowledge only, no collection): the normal reply path
        ov.note("Agentic: no search tool to offer, replied as usual")
        prompt = _build(companion, mood, None, memory_context, history, message, clock=clock,
                                app_data=app_data, who=who, reply_format=reply_format, topics=msg_topics)
        return await _run_rounds(companion, provider, tenant_id, conversation, message, prompt, tools, 1, [],
                                 started, model=model, reply_format=reply_format, distress=distress,
                                 no_window=no_window)
    search_names = {t.name for t in offered}
    # The app's own tools are offered too (search tool names win a clash). An app-tool call here is not
    # run in round 1: round 2 offers the app tools again, after any searches, through the normal pause path.
    app_offered = [t for t in tools if t.name not in search_names]
    prompt = _build(companion, mood, None, memory_context, history, message, clock=clock,
                            app_data=app_data, who=who, reply_format=reply_format, topics=msg_topics)
    prompt[0] = {**prompt[0], "content": prompt[0]["content"] + AGENTIC_NOTE}
    llm_started = time.monotonic()
    raw, calls, wants_app = None, [], False
    try:
        raw, raw_calls = await ai_reply._llm_chat_with_tools(
            prompt, app_tools.to_llm_tools(offered + app_offered), max_tokens=_max_tokens(companion),
            tenant_id=tenant_id, purpose=LLM_PURPOSE, **_model_kw(companion, model))
        normalized = app_tools.normalize_calls(raw_calls)
        calls = [c for c in normalized if c["name"] in search_names]
        wants_app = any(c["name"] in {t.name for t in app_offered} for c in normalized)
    except Exception as exc:
        logger.warning("companion %s: agentic round failed (%s)", companion["id"], type(exc).__name__)
    llm_ms = int((time.monotonic() - llm_started) * 1000)
    memory_lab.generated(bool(calls or wants_app or _has_text(raw)), llm_ms)
    if not calls and not wants_app:
        ov.note(f"Round 1: answered without searching ({llm_ms} ms)")
        return await _finish(companion, tenant_id, conversation, message, raw, [], started, llm_ms, None,
                             reply_format, distress=distress, no_window=no_window)
    if wants_app:
        ov.note("Round 1: asked for an app tool; it is offered again in round 2")

    kb, found, log = None, [], []
    for call in calls:
        query = str(call["args"].get("query") or message)[:500]
        if call["name"] == SEARCH_KNOWLEDGE.name and kb is None:
            kb = await _knowledge(tenant_id, companion, query, history)
            ov.note(f'Round 1: called search_knowledge("{query}") -> {len(kb.passages) if kb else 0} passages')
        elif call["name"] == SEARCH_MEMORY.name:
            hits = await memory_search.search(tenant_id, companion["id"], person["id"], query, with_recent=False)
            block = memory_search.render_hits(hits, shown=memory_context)
            if block:
                found.append(block)
            ov.note(f'Round 1: called search_memory("{query}") -> {len(hits)} hits')
        log.append({"name": call["name"], "args": call["args"], "ok": True})
    context = "\n".join(part for part in [memory_context] + found if part)
    prompt = _build(companion, mood, kb, context, history, message, clock=clock,
                            app_data=app_data, who=who, reply_format=reply_format, topics=msg_topics)
    reply = await _run_rounds(companion, provider, tenant_id, conversation, message, prompt, tools, 2, log, started,
                              model=model, kb=kb, reply_format=reply_format, distress=distress,
                              no_window=no_window)
    total = int((time.monotonic() - started) * 1000)
    ov.note(f"Round 2: reply written ({total} ms total)" if reply.status == "done"
            else f"Round 2: paused for app tools ({total} ms so far)")
    return reply


def _provider(companion: dict):
    return provider_for(companion.get("memory_level") or 1, companion.get("memory_engine") or "card")


def _mood(conversation: dict, companion: dict) -> str:
    return conversation.get("mood") or companion.get("default_mood") or "calm"


async def _run_rounds(companion: dict, provider: str, tenant_id: str, conversation: dict, user_message: str,
                      prompt: list[dict], tools: list[AppTool], round_no: int, tool_log: list[dict],
                      started: float, *, model: str | None = None, kb: KbResult | None = None,
                      reply_format: ReplyFormat | None = None, app_data: str | None = None,
                      distress: bool = False, no_window: bool = False) -> CompanionReply:
    """One LLM round. Either pauses for app tools (status tool_call) or finishes the reply.
    kb: the passages in the prompt. It rides along (and into a paused turn's state) so the finished
    reply can be checked against what was really supplied. reply_format rides along the same way, and
    app_data too (for the chart guard and the 7-day app data log; birth details already removed)."""
    companion_id = companion["id"]
    trace.note(rounds=round_no)
    use_tools = bool(tools) and round_no < MAX_ROUNDS
    llm_started = time.monotonic()
    raw, calls = None, []
    with request_diagnostics.stage("reply_generation"):
        try:
            if use_tools and (rb_session := companion.get("_release_b")):
                raw, raw_calls = await rb_session.chat(prompt, app_tools.to_llm_tools(tools),
                                                       max_tokens=_max_tokens(companion), temperature=TOOLS_TEMPERATURE)
                calls = app_tools.normalize_calls(raw_calls)
            elif use_tools and (session := companion.get("_pilot")):
                raw, raw_calls = await session.chat(prompt, app_tools.to_llm_tools(tools))
                calls = app_tools.normalize_calls(raw_calls)
            elif use_tools:
                raw, raw_calls = await ai_reply._llm_chat_with_tools(
                    prompt, app_tools.to_llm_tools(tools), max_tokens=_max_tokens(companion),
                    tenant_id=tenant_id, purpose=LLM_PURPOSE, **_model_kw(companion, model, kb),
                )
                calls = app_tools.normalize_calls(raw_calls)
            else:
                raw = await _chat(companion, tenant_id, prompt, model, kb)
        except Exception as exc:
            logger.warning("companion %s: LLM call failed on round %d (%s)", companion_id, round_no, type(exc).__name__)
            request_diagnostics.failed("reply_generation")
            playground.problem(ai_reply.describe_llm_error(exc))
            reply_failure.record(exc)
    llm_ms = int((time.monotonic() - llm_started) * 1000)

    memory_lab.generated(bool(calls or _has_text(raw, with_format=reply_format is not None)), llm_ms)
    known = {t.name for t in tools}
    if calls and not any(c["name"] in known for c in calls):
        # The AI asked only for tools the app never sent: answer "tool unavailable" ourselves
        # and go straight to the next round instead of handing the app nothing to run.
        extra, log = app_tools.round_messages(provider, raw or "", calls, [], known)
        return await _run_rounds(companion, provider, tenant_id, conversation, user_message,
                                 prompt + extra, tools, round_no + 1, tool_log + log, started, model=model, kb=kb,
                                 reply_format=reply_format, app_data=app_data, distress=distress,
                                 no_window=no_window)
    if calls:
        state = {"prompt": prompt, "calls": calls, "assistant_text": raw or "",
                 "user_message": user_message, "tool_log": tool_log}
        if origin := memory_lab.origin_for(tenant_id):
            state["lab_origin"] = origin
        if native := native_binding.for_conversation(tenant_id, companion, conversation):
            state["native_scope"] = native.identity.idempotency_key(conversation["id"])
            state["said_at"] = _said_at(started)
            state["said_on"] = _SAID_ON.get()
        if rb_session := companion.get("_release_b"):   # when and where they spoke, for the resumed half
            state["said_at"] = rb_session.observation_at.timestamp()
            state["said_on"] = _SAID_ON.get()
            state["said_zone"] = rb_session.timezone_name
        if session := companion.get("_pilot"):
            session.protect_pending(state)
            state.update(pilot_started=session.started, pilot_public=session.public,
                         pilot_chart=session.chart, pilot_history=session.safe_history())
        if model:
            state["model"] = model
        if test_id := playground.test_agent_id():   # the resumed half stays on the test setup
            state["test_agent_id"] = test_id
        if kb is not None:
            state["kb"] = kb.to_json()
        if reply_format is not None:
            state["reply_format"] = reply_format.model_dump()
            state["asked"] = reply_format.asked   # not in the dump: the questions are never the request's
        if app_data:   # the chart guard (when on) and the app data log read it after the tools
            state["app_data"] = strip_app_data(app_data)
        if companion.get("reply_language"):   # the sorry and handoff lines after the tools speak it too
            state["reply_language"] = companion["reply_language"]
        if distress:
            state["distress"] = True
        if no_window:
            state["no_window"] = True
        if _CLASH.get() is not None:   # the resumed turn still opens with the clash bubble
            state["clash"] = dataclasses.asdict(_CLASH.get())
        if _SENSITIVE.get():           # and still ends with the sensitive close line, with no remedy
            state["sensitive"] = _SENSITIVE.get()
        with request_diagnostics.stage("save_exchange"):
            turn_id = await store.create_pending_turn(
                tenant_id, companion_id, conversation["id"], state, [t.model_dump() for t in tools], round_no)
        logger.info("companion %s: paused for %d tool call(s) on round %d (llm %dms)",
                    companion_id, len(calls), round_no, llm_ms)
        return CompanionReply(
            status="tool_call", turn_id=turn_id, conversation_id=conversation["id"],
            tool_calls=[c for c in calls if c["name"] in known],
        )
    with request_diagnostics.stage("reply_finalize"):
        raw, chart_failed = await _chart_guard(companion, tenant_id, prompt, raw, app_data, kb,
                                               _mood(conversation, companion), model, reply_format,
                                               user_message=user_message)
        if _friend_guard_on(companion) and not distress:
            raw = await _friend_guard(companion, tenant_id, prompt, raw, model, kb)
    return await _finish(companion, tenant_id, conversation, user_message, raw, tool_log, started, llm_ms, kb,
                         reply_format, chart_failed, app_data=app_data, distress=distress,
                         no_window=no_window)


def _friend_finish(text: str, companion: dict, message: str | None) -> str:
    """Code's last checks on a non-distress companion reply, after the redo (friend_guard.py): no safety talk when
    neither this nor the last message had risk (a love message left with only that gets the friend line), no talk
    of its rules, a doctor line when one is due, no third question in a row, no repeated opener."""
    previous, lang = _PREVIOUS_MESSAGE.get(), line_language(companion)
    earlier = [_visible(e) for e in _EARLIER_REPLIES.get()]
    last = earlier[-1] if earlier else None
    text = friend_guard.calm_reply(friend_guard.drop_safety(text, message, previous, last), message, previous, lang)
    text = friend_guard.drop_stock(text, earlier)
    text = friend_guard.add_doctor(friend_guard.drop_rule_talk(text, message, lang), message, lang)
    text = friend_guard.drop_opener(friend_guard.trim_question(text, earlier, message), earlier)
    text = friend_guard.drop_casual(friend_guard.drop_redo_sorry(text, message), message)
    text = friend_guard.drop_unsaid_dates(friend_guard.drop_human_claim(text), _KNOWN_TEXT.get(), _SAID_TEXT.get())
    text = friend_guard.drop_people_repeat(friend_guard.drop_dependency(text, message, lang), message, earlier)
    text = friend_guard.ask_budget(friend_guard.drop_judging(text), message, lang)
    text = friend_guard.no_own_view(text, message, lang)
    return friend_guard.respectful(text, lang)


def _friend_guard_on(companion: dict) -> bool:
    """The friend guard and code's own helpline sentence are for companion characters, never astrology ones
    (user rule 15 Dec: nothing changes in AstroTamil)."""
    return not companion.get("chart_guard") and companion.get("industry") != "astrology"


# Per-turn notes for companion characters (Anbu V5 review, 15 Dec): after a crisis chat the model kept asking
# "are you safe?" on a love message or an Anril question (S9, S14), and saved "coffee pidikkum", said right after
# the daughter came up, as the daughter's like (M3). Code adds these to every turn; astrology never gets them.
FRIEND_NOTES = """FRIEND NOTES (from the app, for every reply):
- Judge risk from THIS message only. If THIS message shows no sign of danger, self-harm or being hurt, answer \
what it says like a friend: no "are you safe" question and no helpline, even if earlier messages were about a \
crisis. If THIS message has any such sign, even an indirect one ("mudiyala", "vittudalaam"), safety comes first.
- When the person tells a like, habit or detail and it is unclear whose it is (theirs, or someone they just \
talked about), ask once whose it is ("Idhu ungalukka, illa <name>-kka?") before treating it as known.
- A passing mood (tired today, bored now) is about today only, never who they are."""


def _build(companion: dict, *args, **kwargs) -> list[dict]:
    """build_messages, plus FRIEND_NOTES at the end of the system prompt for companion characters."""
    with request_diagnostics.stage("prompt_build"):
        prompt = build_messages(companion, *args, **kwargs)
        memory_supplied = bool(args[2] if len(args) > 2 else kwargs.get("memory_context"))
        memory_lab.prompt_built(memory_supplied)
        if _friend_guard_on(companion) and prompt and prompt[0].get("role") == "system":
            prompt[0] = {**prompt[0], "content": f"{prompt[0]['content']}\n\n{FRIEND_NOTES}"}
        return prompt


def _helpline(text: str, companion: dict) -> tuple[str, bool]:
    """Distress reply: astrology keeps with_helpline as before; others get code's helpline sentence in place of
    the model's own (Anbu S5: "They are available 24/7" before the helpline was named)."""
    if not _friend_guard_on(companion):
        return crisis.with_helpline(text, line_language(companion))
    cleaned = crisis.clean_helpline(text, line_language(companion))
    return cleaned, cleaned != text


# V16 (V14 G3, H1, J1, X5): the first redo of a flat one-liner was often just as flat; a second redo is asked
# only while the redo still breaks a rule, so a clean draft still costs one call.
FRIEND_REDOS = 2


async def _friend_guard(companion: dict, tenant_id: str, prompt: list[dict], raw: str | None,
                        model: str | None, kb: KbResult | None) -> str | None:
    """Up to FRIEND_REDOS redos while the draft breaks a friend rule (friend_guard.problems); the version with the
    fewest problems is kept. A failed or empty redo keeps the best so far: a reply always goes out."""
    if not _has_text(raw):
        return raw
    earlier = [_visible(m["content"]) for m in prompt if m.get("role") == "assistant" and m.get("content")]
    said = [m["content"] for m in prompt if m.get("role") == "user" and isinstance(m.get("content"), str)]
    _KNOWN_TEXT.set(_known_text(prompt))
    _SAID_TEXT.set("\n".join(said))
    found = friend_guard.problems(_visible(raw), earlier, message=said[-1] if said else None,
                                  previous=said[-2] if len(said) > 1 else None, lang=line_language(companion),
                                  said=said)
    if not found:
        return raw
    best, best_found = raw, found
    for _ in range(FRIEND_REDOS):
        trace.note(friend_guard="; ".join(f[:40] for f in best_found))
        try:
            redo = await _chat(companion, tenant_id, prompt + [
                {"role": "assistant", "content": best},
                {"role": "user", "content": friend_guard.redo_note(best_found)}], model, kb)
        except Exception as exc:
            logger.warning("companion %s: friend guard redo failed (%s)", companion["id"], type(exc).__name__)
            return best
        if not _has_text(redo):
            return best
        redo_found = friend_guard.problems(_visible(redo), earlier, message=said[-1] if said else None,
                                           previous=said[-2] if len(said) > 1 else None,
                                           lang=line_language(companion), said=said)
        if len(redo_found) <= len(best_found):   # a redo that breaks more rules than the draft is not used
            best, best_found = redo, redo_found
        if not best_found:
            break
    return best


async def _chart_guard(companion: dict, tenant_id: str, prompt: list[dict], raw: str | None,
                       app_data: str | None, kb: KbResult | None, mood: str, model: str | None,
                       reply_format: ReplyFormat | None, user_message: str | None = None) -> tuple[str | None, bool]:
    """Chart guard, part 2: (raw reply to use, handed off?). Checks every reply for chart_guard characters
    against the chart (when present) and the [window: ...] shape (when a window/verdict question is asked),
    plus banned promise words across all characters, except the fallback and handoff lines.
    Example: draft "Guru is in your 7th house" (chart: Guru in Simmam, house 8; today house 1 from rasi)
    -> one redo with that fact listed -> "Guru is in Simmam, your 8th house..." -> sent. A redo whose
    window shape is still invalid drops [window: ...]; a redo whose chart fact or promise word is still
    wrong (or fails) cuts bad sentences or returns (draft, True) for the handoff line."""
    if not _has_text(raw):
        return raw, False
    if not _visible(raw).strip():   # empty after stripping tags -> fallback "sorry" line
        return raw, False
    basis = _read_reply(raw, mood, kb, companion, reply_format)[2]
    if _handed_off(basis, companion):   # already the handoff line
        return raw, False
    guard = bool(companion.get("chart_guard"))
    chart = chart_check.parse_app_data(app_data) if guard and app_data else None
    if chart is not None and chart.empty():
        chart = None
    kind = window_kind(companion, user_message, is_small_talk(kb)) if guard and user_message else None
    # promise words: astrology characters only for now. A shop's "100% refund" is policy, not a promise (review 7 Dec).
    promise_words = astrology.PROMISE_WORDS if guard else ()
    earlier = next((m.get("content") for m in reversed(prompt) if m.get("role") == "assistant"), None)
    linked = _linked_for(companion, user_message, app_data) if kind else None
    # the sheet's 'soft' check: advice, not orders; a crisis or a health answer may say "don't" (safety)
    order_words = (astrology.ORDER_WORDS if guard and not crisis.is_distress(user_message)
                   and "health" not in chip_repeats.topics(user_message or "") else ())
    def _lifespan(vis: str) -> list[str]:   # rule 29's refusal line may name ஆயுள் (eval 8 Dec)
        return astrology.lifespan_sentences(vis, asked=astrology.asks_lifespan(user_message)) if guard else []
    family = astrology.family_member(user_message) if guard and app_data else None

    def _refusals(vis: str) -> list[str]:   # close family: code's line already said it (AstroTamil 8 Dec answer 2)
        return astrology.family_refusals(vis) if family else []

    def _window_problem(win: str) -> str | None:
        return (astrology.window_problem(win, kind) or astrology.window_period_problem(win, linked)
                or astrology.needs_caution(win, linked, kind))

    def _problems(draft: str | None) -> list[str]:
        vis = _visible(draft)
        found = chart_check.find_wrong(chart, vis, earlier=earlier, question=user_message) if chart is not None else []
        if kind and linked is None and (win := window_of(draft)):   # with linked periods, code writes the line
            if prob := _window_problem(win):
                found = [*found, f"[window: {win}]: {prob}"]
        for sent in promise_check.promise_sentences(vis, promise_words):
            word = promise_check.first_promise_word(sent, promise_words)
            found = [*found, f"no promise words: say it as a chance ({word})"]
        for sent in promise_check.word_sentences(vis, order_words):
            word = promise_check.first_promise_word(sent, order_words)
            found = [*found, f"say it as gentle advice, not an order ({word}): e.g. கவனமா இருங்க, பொறுமையா செய்யலாம்"]
        if _lifespan(vis):
            found = [*found, "never speak of lifespan or how long anyone lives (ஆயுள்): speak of health and care"]
        if _refusals(vis):
            found = [*found, f"close family ({family}): code's first line already says a profile is needed. Don't "
                             "refuse, don't say you lack their chart, don't ask for a profile: read this person's "
                             "own chart"]
        return found

    wrong = _problems(raw)
    if guard:
        memory_lab.reply_event("reply_validation", "failed" if wrong else "passed", code="chart_guard")
    if not wrong:
        return raw, False
    ov = playground.current()
    if ov is not None:
        ov.note(f"Chart check: {len(wrong)} wrong fact(s), redo: " + "; ".join(wrong[:3]))
    redo = None
    try:
        redo = await _chat(companion, tenant_id, prompt + [
            {"role": "assistant", "content": raw}, {"role": "user", "content": _redo_note(wrong)}], model, kb)
    except Exception as exc:
        logger.warning("companion %s: chart redo failed (%s)", companion["id"], type(exc).__name__)
    candidate = redo if _has_text(redo) else raw
    still = _problems(redo) if _has_text(redo) else wrong
    trimmed = None
    if still:
        still_win = bool(kind and (win := window_of(candidate)) and _window_problem(win))
        base = drop_window(candidate) if still_win else candidate
        if linked is not None and kind and not window_of(base):
            # the model's line still fails (or is missing): code writes it from the linked periods (eval 7 Dec)
            base = f"{base}\n[window: {astrology.code_window_line(linked, kind)}]"   # after the [mood] tag (eval 7 Dec)
        still_chart = chart is not None and bool(
            chart_check.find_wrong(chart, _visible(base), earlier=earlier, question=user_message))
        still_promise = bool(promise_check.promise_sentences(_visible(base), promise_words))
        still_order = bool(promise_check.word_sentences(_visible(base), order_words) or _lifespan(_visible(base))
                           or _refusals(_visible(base)))
        if still_chart or still_promise or still_order:
            def extra_check(vis_piece: str) -> bool:
                return bool(promise_check.promise_sentences(vis_piece, promise_words)
                            or promise_check.word_sentences(vis_piece, order_words) or _lifespan(vis_piece)
                            or _refusals(vis_piece))
            trimmed = _drop_wrong(chart, base, earlier=earlier, extra_check=extra_check, question=user_message)
        else:
            words = re.sub(r"(?m)^[ \t]*-{3,}[ \t]*$", "", _visible(base))
            trimmed = base if words.strip() and _has_text(base, with_format=True) else None
    outcome = "ok" if not still else "trimmed" if trimmed else "handoff"
    logger.info("companion %s: chart check wrong=%d redo=%s", companion["id"], len(wrong), outcome)
    trace.note(chart_wrong=len(wrong), chart_redo=outcome)
    if ov is not None:
        ov.note("Chart check: redo passed" if not still else
                f"Chart check: redo still wrong ({'; '.join(still[:3])}), "
                + ("cut those sentences" if trimmed else "sent the handoff line"))
    if not still:
        return redo, False
    return (trimmed, False) if trimmed else (raw, True)


# A reply cut into pieces for _drop_wrong: a tag ([mood: calm], [chips: ...]) is one piece and always kept, except
# [window: ...] and [remedy: ...], which the person sees and which can state a chart fact: checked like a sentence;
# else a sentence, a line end, a char.
_PIECE = re.compile(r"\[\s*\w+\s*:[^\]]*\]|[^.!?।\n\[]+[.!?।]*|\n|.", re.S)
_WINDOW_TAG = re.compile(r"^\[\s*(?:window|remedy)\s*:", re.I)


def _linked_for(companion: dict, message: str | None, app_data: str | None) -> "astrology.Linked | None":
    """The periods code works out for a timing question from the business's rule book (companions.period_rules),
    for chart_guard characters only. None = no table, not a when / yes-no question, no matching rule, or no chart.
    Example: Jothidar, "business-la eppo laabam varum?", ரிஷப lagna -> rule 2.1, running புதன் புத்தி linked."""
    if not (companion.get("chart_guard") and app_data and message and window_kind(companion, message)):
        return None
    rule = _timing_rule(companion, message)
    if rule is None:
        return None
    chart = chart_check.parse_app_data(strip_app_data(app_data))
    return None if chart.empty() else astrology.linked_periods(chart, rule, _TODAY.get())


def _rulebook_text(companion: dict, message: str | None, app_data: str | None) -> str:
    """The facts code works out from the business's books for this question (astrology characters): the linked
    periods of a timing question, a focus house (staff -> the 3rd house), and a செவ்வாய் தோஷம் cancellation."""
    if not (companion.get("chart_guard") and app_data and message):
        return ""
    chart = chart_check.parse_app_data(strip_app_data(app_data))
    if chart.empty():
        return ""
    focus = astrology.match_focus_rule(message, companion.get("period_rules") or [])
    member = astrology.family_member(message)
    parts = (astrology.family_block(member) if member else "",
             astrology.linked_block(_linked_for(companion, message, app_data)),
             astrology.focus_block(chart, focus), astrology.dosham_block(chart, message))
    return "\n".join(p for p in parts if p)


def _abuse_line(companion: dict, person: dict | None, message: str, app_data: str | None) -> str:
    """Code's safety line for violence at home, by who asks (the message, then the app's profile gender) and where
    (their phone's zone, else the character's): India gets 112 and, for a woman or when unknown, 181. Astrology
    characters (AstroTamil) keep the 10 Dec line in their own language; others get the caring line in the app's
    reply_language, else the message's own, else the character's."""
    try:
        gender = (json.loads(app_data) if app_data else {}).get("gender")
    except (ValueError, AttributeError):
        gender = None
    zone = memory_card.zone_for(companion, (person or {}).get("timezone"))
    astrology = companion.get("industry") == "astrology"   # AstroTamil's 10 Dec line and language, unchanged
    # the app's language when we have the line in it (Hindi etc. fall back to "en"), else the message's own (S6)
    app_code = companion.get("reply_language_code") if companion.get("reply_language") in LANGUAGES.values() else None
    language = (line_language(companion) if astrology
                else app_code or crisis.abuse_message_language(message) or line_language(companion))
    return crisis.abuse_line(language, crisis.asker_is_woman(message, gender),
                             zone.key in crisis.INDIA_ZONES, astrology=astrology)


def _off_topic(companion: dict, message: str | None, distress: bool) -> bool:
    """A daily prediction or lucky number for an astrology character: code's one polite line (the sheet suite's
    off_topic tag; eval 7 Dec: 'naalaiku enakku naal eppadi irukkum?' got a full reading)."""
    if not companion.get("chart_guard") or distress:
        return False
    return astrology.is_off_topic(message, bool((_timing_rule(companion, message) or {}).get("no_verdict")))


def _window_rules(raw: str | None, companion: dict, message: str | None, app_data: str | None,
                  kb: KbResult | None, slot, no_window: bool = False) -> str | None:
    """The window line's last rules, live and eval alike: none on a non-prediction (or when phase 2 says so), and
    none on a no-verdict topic (gold, shares, investment: only the period, in the reply)."""
    if no_window or (slot is None and window_kind(companion, message, is_small_talk(kb)) is None):
        return drop_window(raw)
    linked = _linked_for(companion, message, app_data)
    if linked is None or not raw:
        return raw
    if linked.no_verdict:
        # gold, shares, investment: the period opens the reply, never a yes or no (the sheet's "when" opening)
        return f"{drop_window(raw)}\n[window: {astrology.neutral_window_line(linked)}]"
    kind = window_kind(companion, message, is_small_talk(kb))
    # code knows the rule book's periods: it writes the line, the same words every time (eval 7 Dec: the model
    # wrote "டிசம்பர் 2026" once and "டிசம்பர் 2026 வரை" on the repeat)
    return f"{drop_window(raw)}\n[window: {astrology.code_window_line(linked, kind)}]" if kind else raw


def _timing_rule(companion: dict, message: str | None) -> dict | None:
    """The period rule for this question: close family first (AstroTamil 8 Dec answer 2: "En husband salary hike"
    reads her 7th house, not the salary rule), else the business's rule book."""
    if companion.get("chart_guard") and (family := astrology.family_rule(message)):
        return family
    rules = [r for r in companion.get("period_rules") or []
             if isinstance(r, dict) and (r.get("lords") or r.get("karakas") or r.get("in_houses"))]
    return astrology.match_period_rule(message, rules)


def _date_periods(text: str, shape: dict, companion: dict, app_data: str | None,
                  question: str | None = None) -> tuple[str, dict]:
    """The last word on dates: a புத்தி / தசை the reply the person sees names without its dates gets them from the
    chart (astrology.add_period_dates), at its first mention across the bubbles. Runs after shaping, because the
    bubble cap can cut a dated sentence after the chart guard passed the reply (full eval 9 Dec)."""
    if not companion.get("chart_guard") or not app_data or not text:
        return text, shape
    chart = chart_check.parse_app_data(strip_app_data(app_data))
    todo = [] if chart.empty() else chart_check.undated_periods(chart, text, question=question)
    if not todo:
        return text, shape
    if not shape.get("bubbles"):
        return astrology.add_period_dates(chart, text, todo), shape
    bubbles = [astrology.add_period_dates(chart, b, todo) for b in shape["bubbles"]]
    return "\n\n".join(bubbles), {**shape, "bubbles": bubbles}


async def _clash_first(tenant_id: str, text: str, shape: dict, companion: dict,
                       message: str) -> tuple[str, dict]:
    """Code's clash bubble first (chat_facts.clash_line), then the answer in the bubbles left (AstroTamil 9 Dec,
    point 5), always with the client's ending 1 (10 Dec, point 2)."""
    clash, held = _CLASH.get(), _FACTS.get()
    _CLASH.set(None)   # told once
    language = "ta" if re.search(r"[\u0B80-\u0BFF]", text) else line_language(companion) or "en"
    line = chat_facts.clash_line(language, clash, _TODAY.get() or datetime.now(timezone.utc).date(), message)
    if shape.get("bubbles"):
        bubbles = [line, *fit_bubbles(shape["bubbles"], MAX_BUBBLES - 1)]
        text, shape = "\n\n".join(bubbles), {**shape, "bubbles": bubbles}
    else:
        text = f"{line}\n\n{text}"
    if held:
        record = chat_facts.mark_told(dict(held[1]), clash)
        _FACTS.set((held[0], record))
        if playground.current() is None and _FACTS_SAVE.get():
            await store.set_chat_facts(tenant_id, held[0], record)
    return text, shape


def _sensitive_close(text: str, shape: dict, companion: dict) -> tuple[str, dict]:
    """A sensitive question's reply ends with code's line (talking to our astrologer will help more), shows the
    astrologer card, and counts as an answer. The line goes on the last bubble, in the reply's own script."""
    language = "ta" if re.search(r"[\u0B80-\u0BFF]", text) else line_language(companion) or "en"
    line = astrology.SENSITIVE_CLOSE.get(language, astrology.SENSITIVE_CLOSE["en"])
    if line in text:
        return text, shape
    shape = dict(shape)
    if shape.get("show_astrologer_card") is not None:
        shape["show_astrologer_card"] = True
    if shape.get("tag") in ("ask_back", "need_details", "greeting"):
        shape["tag"] = "counted"
    if not shape.get("bubbles"):
        return f"{text.rstrip()}\n{line}", shape
    bubbles = [*shape["bubbles"][:-1], f"{shape['bubbles'][-1].rstrip()}\n{line}"]
    return "\n\n".join(bubbles), {**shape, "bubbles": bubbles}


def _each_bubble(text: str, shape: dict, step) -> tuple[str, dict]:
    """One text step applied to the reply and to each bubble alike, so the two never differ."""
    if not shape.get("bubbles"):
        return step(text), shape
    bubbles = [step(b) for b in shape["bubbles"]]
    return "\n\n".join(bubbles), {**shape, "bubbles": bubbles}


def _profile_reading(text: str, fmt: ReplyFormat | None) -> bool:
    """A reply tagged need_details ("another person's profile is needed") that asks nothing back is a reading: for a
    close-family question that tag is expected, and code's line is the profile ask (full eval 9 Dec: "மகனின் ஜாதகம்
    எப்படி பார்ப்பது?" read in full, tagged need_details, lost the line). One with a question back is not."""
    return fmt is not None and read_format(text, fmt).tag == "need_details" and not _asks_back(text)


def _asks_back(text: str | None) -> bool:
    """The reply the person sees asks something. Only the visible text counts: a [chips: ...] line is full of "?"
    (live re-run 9 Dec: "[chips: கல்யாணம் எப்போது நடக்கும்? | ...]" passed for a question, so the clash question
    was never asked). '[tag: counted] உங்க 7ம் இடம்.\n[chips: எப்போ? | ...]' -> False; 'இதுல எது சரிங்க?' -> True."""
    visible = strip_tags(text or "")
    return "?" in visible or "\uff1f" in visible


def _family_opening(text: str, companion: dict, message: str | None, app_data: str | None, basis: str | None,
                    code_line: bool, distress: bool, fmt: ReplyFormat | None, kb: KbResult | None) -> str:
    """A close-family question opens with code's profile line, before the verdict line (AstroTamil 8 Dec answer 2).
    Readings only: not code's own lines, a hand-off, the fallback line, a question back, small talk, a crisis,
    or with no chart to read (code review 8 Dec)."""
    if (not companion.get("chart_guard") or code_line or distress or not app_data or basis is None
            or _handed_off(basis, companion) or (_not_an_answer(text, fmt) and not _profile_reading(text, fmt))
            or is_small_talk(kb)
            or not (member := astrology.family_member(message))
            or chart_check.parse_app_data(strip_app_data(app_data)).empty()
            or _family_line_shown_today(member) or _SENSITIVE.get()):
        return text
    return put_first(text, astrology.family_line(member))


def _family_line_shown_today(member: str) -> bool:
    """The member's profile line already opened a reply on the person's day: {"family_line_on": {"husband":
    "2026-12-09"}} on 9 Dec -> True for "husband", False for "mother"."""
    held, today = _FACTS.get(), _TODAY.get()
    return bool(held and today) and (held[1].get("family_line_on") or {}).get(member) == today.isoformat()


async def _note_family_line(tenant_id: str, text: str, message: str | None) -> None:
    """After a saved reply that opened with a member's profile line: remember today for that member, so the next
    question about them today goes straight to the verdict. Only today's dates are kept."""
    held, today = _FACTS.get(), _TODAY.get()
    member = astrology.family_member(message)
    if not (held and today and member) or astrology.family_line(member) not in text:
        return
    person_id, record = held
    day = today.isoformat()
    on = {m: d for m, d in (record.get("family_line_on") or {}).items() if d == day}
    record = {**record, "family_line_on": {**on, member: day}}
    _FACTS.set((person_id, record))
    if playground.current() is None and _FACTS_SAVE.get():   # memory off: read for safety, never saved
        await store.set_chat_facts(tenant_id, person_id, record)


def _ensure_remedy(raw: str | None, companion: dict, message: str | None, kb: KbResult | None,
                   distress: bool) -> str | None:
    """A real reading from an astrology character always carries one simple remedy (the sheet, rule 3): when the
    model gave none, code adds the rule book's பரிகாரம் for the topic (else a lamp on Thursday or Saturday).
    Not for small talk, a crisis, or code's own lines (porutham, care, off-topic)."""
    if not raw or distress or not companion.get("chart_guard") or is_small_talk(kb) or _off_topic(companion, message, distress):
        return raw
    focus = astrology.match_focus_rule(message, companion.get("period_rules") or [])
    reading = (window_kind(companion, message) or chip_repeats.topics(message or "") or astrology.asks_dosham(message)
               or focus is not None)
    line = remedy_of(raw)   # the [remedy:] line always shows (last, and the bubble cap keeps the last line), so
    # it is judged on its own; a remedy word only in the body can go with a sentence the cap drops (eval 7 Dec)
    if not reading or astrology.has_remedy(line if line is not None else _visible(raw)):
        return raw
    raw = drop_remedy(raw)   # a remedy line with no remedy words in it ("…பெருமாளை வணங்குங்க") is replaced
    rule = _timing_rule(companion, message)
    remedy = ((rule or {}).get("remedy") or (focus or {}).get("remedy")
              or (astrology.DOSHAM_REMEDY if astrology.asks_dosham(message) else astrology.DEFAULT_REMEDY))
    return f"{raw}\n[remedy: {remedy}]"


def _ensure_doctor(raw: str | None, companion: dict, message: str | None, distress: bool) -> str | None:
    """A health or child-birth answer from an astrology character always says to see a doctor (rule 30): when the
    model left it out, code adds one short line after the reading, before the remedy line. Full eval 9 Dec: "11 years, when will a
    child come?" was sent to astrologers but not to a doctor (1 of 3), so was "3 years, no child yet" (1 of 3).
    Not for a crisis (its own care shape), code's own lines, or a reply that already names a doctor."""
    if (not raw or distress or not companion.get("chart_guard") or _off_topic(companion, message, distress)
            or not astrology.wants_doctor(message) or astrology.DOCTOR_WORDS.search(_visible(raw))):
        return raw
    language = "ta" if re.search(r"[\u0B80-\u0BFF]", _visible(raw)) else line_language(companion) or ""
    line = astrology.DOCTOR_LINES.get(language, astrology.DOCTOR_LINES["en"])   # the reply's own script
    # last: place_remedy moves the [remedy:] line under it (live re-run 9 Dec: put before a [remedy:] the model wrote
    # above its reading, the doctor line opened the reply)
    return f"{raw.rstrip()}\n{line}"


def _no_chart_talk(text: str, companion: dict, kb: KbResult | None, message: str | None, distress: bool) -> str:
    """Small talk with no life topic ("hi", "naan romba sad-a feel panren") gets no chart reading from an astrology
    character (the sheet: greetings get no chart talk; sad: the reading only if they asked for one)."""
    if (distress or not companion.get("chart_guard") or not is_small_talk(kb)
            or chip_repeats.topics(message or "")):
        return text
    return drop_sentences(text, astrology.is_chart_talk) or text


def _crisis_shape(text: str, shape: dict, companion: dict) -> tuple[str, dict]:
    """A distress reply: one care bubble of at most reply_format.CRISIS_CHARS, then the helpline sentence in a
    bubble of its own; an astrology character's chart talk goes first (the sheet: "stop astrology").
    Example: 430 characters of comfort, chart reading and 14416 -> ['<care, ~200 chars>', '<the 14416 sentence>']."""
    drop = astrology.is_chart_talk if companion.get("chart_guard") else None
    parts = crisis_bubbles("\n".join(shape["bubbles"]) if shape.get("bubbles") else text, drop)
    if not parts:
        return text, shape
    return "\n\n".join(parts), ({**shape, "bubbles": parts} if shape.get("bubbles") else shape)


def _redo_note(wrong: list[str]) -> str:
    """The one redo's note: chart facts get chart_check's note; window-shape and promise problems get their own
    lines, so a promise-only redo never says "chart facts not in APP DATA".
    Example: ["no promise words: say it as a chance (நிச்சயம்)"] -> "Your last draft broke these reply rules: ..."."""
    rules = [w for w in wrong if w.startswith(("[window:", "no promise words", "say it as gentle advice"))]
    facts = [w for w in wrong if w not in rules]
    if not rules:
        return chart_check.redo_note(facts)
    rule_note = ("Your last draft broke these reply rules:\n" + "\n".join(f"- {w}" for w in rules[:6]) +
                 "\nWrite the reply again, fixing only these. Keep the same friendly tone.\n"
                 "The person never saw that draft: write as if answering for the first time. No sorry, no mention of "
                 "a correction or a mistake.")
    return (chart_check.redo_note(facts) + "\n\nAlso:\n" + rule_note) if facts else rule_note


def _drop_wrong(chart, raw: str | None, earlier: str | None = None, extra_check=None,
                question: str | None = None) -> str | None:
    """The reply without the sentences the chart check or extra_check flags, or None when no answer is left
    (-> the handoff line).
    Example (Guru in Simmam): "Guru is in Simmam, your 8th house. Guru is in your 7th house too. Patience."
    -> "Guru is in Simmam, your 8th house. Patience." Each sentence is checked together with the ones kept
    before it, so "your" and the navamsa carry from sentence to sentence as in find_claims.
    earlier: the previous assistant reply, carried so back-references to a dated period stay valid.
    extra_check: optional predicate on a visible piece (used for banned promise words).
    question: the person's message (which rasi they asked about, or a general dasa question)."""
    kept = ""
    for piece in _PIECE.findall(split_working(raw)[0] or ""):
        if piece.startswith("[") and not _WINDOW_TAG.match(piece) or not piece.strip():
            kept += piece
        elif ((chart is None or not chart_check.find_wrong(chart, _visible(kept + piece), earlier=earlier,
                                                             question=question))
              and (extra_check is None or not extra_check(_visible(piece)))):
            kept += piece
    kept = re.sub(r"[ \t]{2,}", " ", kept)
    # a bubble break with nothing around it is no answer (review 30 Nov: the person saw a bubble reading "---")
    words = re.sub(r"(?m)^[ \t]*-{3,}[ \t]*$", "", _visible(kept))
    return kept if words.strip() and _has_text(kept, with_format=True) else None


def _visible(raw: str | None) -> str:
    """The reply text the person would see: no working block, no [used]/[mood] or reply_format tags."""
    text, _ = parse_used(split_working(raw)[0] or "", 0)
    return strip_tags(place_lines(parse_mood(text, "calm")[0]) or "")   # the window and remedy lines are checked too


def _read_reply(raw: str | None, previous_mood: str, kb: KbResult | None, companion: dict,
                reply_format: ReplyFormat | None = None,
                chart_failed: bool = False) -> tuple[str, str, str | None, list[dict]]:
    """'[mood: calm] [used: 1] Sani 7th house la…' -> (text, mood, basis, sources), both tags removed.
    The label is decided by code from the passages really supplied. An empty reply becomes the
    fallback line with no label: it came from no book and from no reasoning.
    [used: ...] is taken out first, so the mood tag is found even when the model wrote it second.
    [used: talk] (a question back, small talk, a polite decline) is "chat", not a gap. A Strict
    character's "own" answer becomes the handoff line; the label stays "own" so the gap is counted.
    A <working> block (working_step) is cut off first; the Playground shows it.
    reply_format: a reply the model tagged as anything but an answer ([tag: need_details], a button id, ...)
    is "chat" too, so a Strict character's helpline or "use this button" reply is not swapped for the handoff line.
    chart_failed: the chart guard found wrong chart facts twice -> the handoff line, basis "handoff"."""
    raw, working = split_working(raw)
    ov = playground.current()
    if ov is not None:
        ov.working = working
    text, used = parse_used(raw or "", len(kb.passages) if kb else 0)
    text, mood = parse_mood(text, previous_mood, bare=_friend_guard_on(companion))
    text = (drop_code_notes(place_lines(text) or "") or "").strip()   # a when answer's [window: ...] line goes first, [remedy: ...] last
    if not text:
        return fallback_line(line_language(companion)), previous_mood, None, []
    basis, sources = label_reply(kb, used)
    if basis == "own" and (said_talk(raw) or _not_an_answer(text, reply_format)):
        basis = "chat"
    if chart_failed:
        basis, sources = "handoff", []
    if _handed_off(basis, companion):
        text = handoff_line(companion)
    return text, mood, basis, sources


def _not_an_answer(text: str, fmt: ReplyFormat | None) -> bool:
    """True when the app asked for a reply_format and the model tagged this reply as something other than an
    answer: '[tag: helpline] ...' -> True; '[tag: counted] ...', no tag, or no format -> False."""
    return fmt is not None and read_format(text, fmt).tag not in (None, "counted")


def _handed_off(basis: str | None, companion: dict) -> bool:
    """A Strict character's own-reasoning answer, or a reply the chart guard stopped: _read_reply swapped it
    for the handoff line."""
    return basis == "handoff" or (basis == "own" and companion.get("own_reasoning") is False)


def _has_text(raw: str | None, with_format: bool = False) -> bool:
    """False when the model gave nothing to show (the call failed or only tags came back), i.e. when
    _read_reply answers with the fallback line. with_format: the [tag:] [button:] [chips:] tags of a
    reply_format count as tags too, so '[mood: calm] [tag: counted] [chips: none]' is nothing to show."""
    text, _ = parse_used(split_working(raw)[0] or "", 0)
    text = drop_code_notes(place_lines(parse_mood(text, "calm")[0]) or "") or ""
    return bool((strip_tags(text) if with_format else text).strip())


def _finish_wording(text: str, app_data: str | None, question: str | None = None) -> str:
    """An astrology reply's last wording fixes: the running தசை never alone (rule 40), spoken Tamil and spelling,
    dates as month and year, and the no-sign line worded unlike this chat's earlier replies (AstroTamil 8 Dec)."""
    if app_data and "தசை" in text:   # most replies name no dasa: skip the parse
        chart = chart_check.parse_app_data(app_data)
        text = chart_check.add_running_bhukti(None if chart.empty() else chart, text, question)
    text = astrology.month_year_dates(astrology.spoken_tamil(text))   # never the app's raw "2029-12-02"
    return astrology.vary_no_sign(text, _EARLIER_REPLIES.get())


def _shape(text: str, raw: str | None, basis: str | None, kb: KbResult | None, companion: dict,
           fmt: ReplyFormat | None) -> tuple[str, dict]:
    """(text for CompanionReply.text and the saved chat, the four reply_format fields). No format: text without its tag,
    button and chips slots, all four None. With one: text = the bubbles joined by a blank line, never a tag, separator or chip.
    Example: '[tag: counted] Guru 7th la.\n---\nNalla time.\n[chips: Eppo? | Velai?]' ->
    ('Guru 7th la.\n\nNalla time.', {"bubbles": [...2], "chips": ["Eppo?", "Velai?"], "button": None, "tag": "counted"})"""
    if fmt is None:
        return drop_format_tags(text), {"bubbles": None, "chips": None, "button": None, "tag": None}
    handed = _handed_off(basis, companion)
    read = read_format(text, fmt)
    if handed:   # text is already the hand-off line: the model's chip ideas are only in its own reply
        read = read._replace(chips=read_format(raw or "", fmt).chips)
    shaped = finalize(read, fmt, small_talk=is_small_talk(kb), handed_off=handed,
                      failed=not _has_text(raw, with_format=True), text=text,
                      fallback_text=handoff_line(companion) if handed else fallback_line(line_language(companion)))
    return "\n\n".join(shaped.bubbles), shaped._asdict()


def _logged_basis(basis: str | None, shape: dict, fmt: ReplyFormat | None) -> str | None:
    """The question log's label. The model choosing the handoff button (e.g. "astrologer") is a question
    the files did not answer, so it is "handoff" (on the Missing answers list), not "chat"."""
    if basis == "chat" and fmt is not None and shape.get("button") and any(
            b.handoff and b.id == shape["button"] for b in fmt.buttons):
        return "handoff"
    return basis


def _shown_basis(basis: str | None, companion: dict) -> str | None:
    """The label the person sees. A Strict character (own_reasoning off) answers "own" with the
    handoff line; showing "own reading" on that would be wrong. The
    question log still gets "own", so the owner's missing-answers list keeps counting it."""
    return None if _handed_off(basis, companion) else basis


async def _finish(companion: dict, tenant_id: str, conversation: dict, user_message: str, raw: str | None,
                  tool_log: list[dict], started: float, llm_ms: int, kb: KbResult | None = None,
                  reply_format: ReplyFormat | None = None, chart_failed: bool = False,
                  app_data: str | None = None, code_note: str | None = None,
                  distress: bool = False, no_window: bool = False) -> CompanionReply:
    """app_data: what the app sent with this message; a live reply keeps it 7 days (app_data_log.py).
    code_note: why code wrote or modified the assistant reply (saved on companion_messages.code_note).
    distress: True when the user message matched crisis.DISTRESS, guaranteeing 14416 in the reply."""
    companion_id = companion["id"]
    with request_diagnostics.stage("reply_finalize"):
        slot = _VERDICT.get()
        raw = verdicts.keep(raw, slot)   # a repeat question gets its saved verdict back, word for word
        raw = _window_rules(raw, companion, user_message, app_data, kb, slot, no_window)
        sensitive = _SENSITIVE.get()
        if sensitive and code_note is None:   # no verdict and no remedy (AstroTamil 9 Dec, point 3)
            raw = drop_remedy(drop_window(raw))
            code_note = f"sensitive: {sensitive}; no verdict or remedy, close line added by code"
        elif code_note is None:   # code's own lines (porutham, crisis hold, off-topic) are not readings
            raw = _ensure_remedy(raw, companion, user_message, kb, distress)
            raw = _ensure_doctor(raw, companion, user_message, distress)
        text, mood, basis, sources = _read_reply(raw, _mood(conversation, companion), kb, companion,
                                                 reply_format, chart_failed)
        if sensitive and not _handed_off(basis, companion):   # code's close line is the one referral
            text = drop_sentences(text, astrology.sensitive_drop) or text
        if code_note is None and _handed_off(basis, companion):
            code_note = ("handoff line: the chart facts in the draft were wrong twice" if basis == "handoff"
                         else "handoff line: no book passage answered this and own reasoning is off")
        text = name_once.drop_name(text, _DROP_NAMES.get())   # the name opens only the day's first reply
        if _DROP_GREETING.get():   # so does a greeting, unless they greeted
            text = name_once.drop_greeting(text)
        text = _no_chart_talk(text, companion, kb, user_message, distress)
        if companion.get("chart_guard"):
            text = _finish_wording(text, app_data, user_message)
        text = _family_opening(text, companion, user_message, app_data, basis, code_note is not None, distress,
                               reply_format, kb)
        if distress:
            text, added = _helpline(text, companion)
            if added and code_note is None:
                code_note = "helpline line added by code: distress words in this message"
        elif _friend_guard_on(companion):   # no risk in THIS message: no "are you safe" lines (Anbu V6: S9, S14)
            text = _friend_finish(text, companion, user_message)
        text, shape = await _shaped(tenant_id, text, raw, basis, kb, companion, reply_format, user_message,
                                    conversation["end_user_id"])
        text, shape = _date_periods(text, shape, companion, app_data, user_message)
        if companion.get("chart_guard"):   # the verdict word alone, the period on the next line (AstroTamil 9 Dec)
            text, shape = _each_bubble(text, shape, split_verdict)
        if sensitive and not _handed_off(basis, companion):
            text, shape = _sensitive_close(text, shape, companion)
        if _CLASH.get() is not None and _has_text(raw, with_format=reply_format is not None):
            text, shape = await _clash_first(tenant_id, text, shape, companion, user_message)
        if distress:   # one short care bubble, then the helpline in its own bubble (eval 7 Dec: 430 characters in one)
            text, shape = _crisis_shape(text, shape, companion)
    if not _has_text(raw, with_format=reply_format is not None):
        # The AI call failed (or came back empty): the person gets the sorry line, and nothing is saved,
        # so it isn't counted toward the memory step and isn't read back as something the character said.
        request_diagnostics.failed("reply_generation", "reply_unavailable")
        logger.info("companion %s: reply failed, turn not saved", companion_id)
        return CompanionReply(status="done", text=text, mood=mood, conversation_id=conversation["id"],
                              reason=reply_failure.take(), **shape)

    # Saved with secrets hidden ("my OTP is [hidden]"); the prompt got the message as typed.
    session = companion.get("_pilot")
    if session and not await session.current():
        request_diagnostics.failed("reply_finalize", "reply_unavailable")
        return CompanionReply(status="done", text=fallback_line(line_language(companion)),
                              mood=mood, conversation_id=conversation["id"])
    with request_diagnostics.stage("save_exchange"):
        user_row = await store.save_message(tenant_id, conversation, "user", memory_card.mask_secrets(user_message))
        shown = _shown_basis(basis, companion)
        saved = await store.save_message(tenant_id, conversation, "assistant", memory_card.mask_secrets(text), mood=mood,
                                         tool_calls=tool_log or None, basis=shown, sources=sources, code_note=code_note,
                                         chips=shape.get("chips"), reply_tag=shape.get("tag"))
        if saved and user_row:
            memory_lab.reply_event("final_reply", "passed", message=user_row.get("id"))
        if mood != conversation.get("mood"):
            await store.set_conversation_mood(tenant_id, conversation["id"], mood)
        if companion.get("chart_guard"):
            await _note_family_line(tenant_id, text, user_message)
        if not chart_failed and basis != "handoff":   # a window the chart guard rejected twice is not one to repeat
            await verdicts.remember(slot, raw)   # only a first answer is saved, and keep() left that one as the model wrote it
    rb_session = companion.get("_release_b")
    native = None if rb_session else native_binding.for_conversation(tenant_id, companion, conversation)
    with request_diagnostics.stage("memory_write"):
        try:   # the reply is already saved: a memory problem from here on never costs the person their answer
            if rb_session:
                from app.companion.memory_privacy import scrub_exchange_for_memory_writer

                scrubbed_user, scrubbed_assistant, _ = scrub_exchange_for_memory_writer(
                    user_message,
                    text,
                )
                await rb_session.record_saved_turn(
                    user_row,
                    saved,
                    user_message=scrubbed_user,
                    assistant_message=scrubbed_assistant,
                )
            elif session:
                await session.enqueue(user_row)
            elif native:
                await native.record_saved_turn(user_row, saved, said_at=_said_at(started), said_on=_SAID_ON.get())
            else:
                await _provider(companion).record_turn(
                    tenant_id, companion_id, conversation["end_user_id"], user_message, text)
        except Exception as exc:
            request_diagnostics.failed("memory_write")
            request_diagnostics.memory_write("failed")
            logger.warning("companion %s: memory record failed (%s)", companion_id, type(exc).__name__)
        try:
            if not rb_session and not session and not native:
                _schedule_memory(companion, conversation["end_user_id"])
        except Exception as exc:
            request_diagnostics.failed("memory_write")
            request_diagnostics.memory_write("failed")
            logger.warning("companion %s: memory refresh not scheduled (%s)", companion_id, type(exc).__name__)

    if kb is not None and basis and not playground.changes_search():
        # Background, never raises: the question log keeps only the topic, never the person or the message.
        # A Playground reply with changed search settings is left out: a stricter judge would log
        # "missing answers" and shortcut misses that live chat never had.
        kb_learning.schedule_log(tenant_id, companion_id, kb, _logged_basis(basis, shape, reply_format), sources)

    total_ms = int((time.monotonic() - started) * 1000)
    logger.info("companion %s: reply done (llm %dms, total %dms, basis %s)", companion_id, llm_ms, total_ms, basis)
    if playground.current() is None:   # live replies only: a Playground test is not a customer's reply
        trace.note(tool_calls=len(tool_log))
        used_model = character_model(companion)
        if rb_session:   # Release B picks its own model; with no model call (a code line), the one it would use
            used_model = (rb_session.model_used or rb_session.decision.selected_reply_model_id
                          or rb_session.effective.reply_model_id)
        trace.schedule(tenant_id, companion_id, saved["id"], basis=_logged_basis(basis, shape, reply_format),
                       model=used_model, llm_ms=llm_ms, total_ms=total_ms)
        app_data_log.schedule(tenant_id, companion_id, conversation["end_user_id"], saved["id"], app_data)
    return CompanionReply(
        status="done", text=text, mood=mood, conversation_id=conversation["id"], message_id=saved["id"],
        basis=shown, sources=[{k: s[k] for k in ("document", "page_from", "page_to")} for s in sources], **shape,
    )


async def _forget_release_b(tenant_id: str, person_id: str) -> None:
    """Release B memory is erased too. If this client has Release B agents but Release B isn't running,
    this raises, so the caller says "try again" instead of claiming the person was forgotten."""
    from app.companion import release_b_bootstrap
    from app.routes import release_b_config
    svc = release_b_bootstrap.services()
    if svc is None:
        try:
            has = release_b_config.get_config_store().has_agent_configs(tenant_id)
        except Exception:
            # Settings configured but unreadable: we can't rule out Release B memory, so never claim success.
            has = release_b_bootstrap.storage_expected()
        if has:
            raise ReleaseBNotAvailable("forget_needs_release_b")
        return
    await asyncio.to_thread(svc.service.erase_person, tenant_id, person_id)


async def forget_person(tenant_id: str, external_user_id: str) -> bool:
    """'Forget me', business-wide: wipes this person's chats with every character of the tenant,
    then wipes their facts in every memory engine. A plain user id takes every profile of theirs with it
    ("u42" also forgets "u42~p7"); a profile id forgets just that profile. False if none ever talked here."""
    people = await store.find_person_rows(tenant_id, external_user_id)
    for person in people:
        # Release B's erase marker first: a memory migration writing Card V1 rows at this very moment is
        # then always caught, either by the marker (its own check) or by the Card V1 delete just below.
        await _forget_release_b(tenant_id, person["id"])
        await store.forget_end_user(tenant_id, person["id"])
        for provider in forget_providers():
            await provider.forget(tenant_id, person["id"])
        logger.info("companion: forgot end user %s for tenant %s", person["id"], tenant_id)
    return bool(people)
