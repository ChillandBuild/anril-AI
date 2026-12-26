"""Trying other models in the Playground: one setup, or A against B, without changing the live character.

A test setup is a saved settings row under its own agent id (playground_ids.py), so the real reply, writer,
embedding, memory store and spending paths run on the test models and nothing lands under the live id.

A session exists for a login only while that login's test person exists. Ids are always rebuilt here from
the login, the session and the character: a test agent id sent by a client is never used.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone

from app.companion import config_catalog as catalog
from app.companion import config_changes, engine, playground, playground_ids, release_b_bootstrap, store
from app.companion.agent_config import UNITS_PER_USD, AgentConfig
from app.companion.keys import OWNER_TEST_PREFIX
from app.companion.release_b_engines.contract import Owner, ProviderCallBlocked
from app.companion.release_b_engines.provider_calls import reservation_bound_pico
from app.companion.release_b_runtime import REPLY_MAX_OUTPUT_TOKENS

logger = logging.getLogger(__name__)

MAX_SESSIONS = 3
MAX_AGE = timedelta(days=7)
SIDES_FOR = {"single": ("s",), "compare": ("a", "b")}
_DROP = ("tenant_id", "agent_id", "config_version", "updated_by", "updated_at", "preset_version")
LEDGER_LIMIT = 5000

_RUNNING: set[tuple[str, str]] = set()   # turns running now (tenant, test agent id); this process only
_SAVING: set = set()                     # background "save now" tasks, kept so they aren't collected
DEFAULT_LEASE_TTL_SECONDS = 180.0


class SetupError(Exception):
    """A refusal in plain words. status is the HTTP status, code the screens' machine word."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _not_found() -> SetupError:
    return SetupError(404, "not_found", "That test setup was not found.")


def _busy() -> SetupError:
    return SetupError(409, "busy", "Still answering. Try again in a moment.")


def _unavailable() -> SetupError:
    return SetupError(503, "unavailable", "Testing other models is not available right now. Try again shortly.")


class LeaseLostError(SetupError):
    """Raised when a Playground lease could not be renewed (expired or superseded)."""

    def __init__(self, message: str = "Still answering. Try again in a moment.") -> None:
        super().__init__(409, "busy", message)


def _services():
    svc = release_b_bootstrap.services()
    if svc is None:
        raise _unavailable()
    return svc


def _config_store():
    from app.routes.release_b_config import config_store_if_any
    found = config_store_if_any()
    if found is None:
        raise _unavailable()
    return found


def live_config(tenant_id: str, character_id: str) -> AgentConfig:
    """The character's saved settings on the new memory system, else 409."""
    found = _config_store().get_agent_config_internal(tenant_id, character_id)
    if found is None or found.engine in catalog.LEGACY_ENGINES:
        raise SetupError(409, "not_applicable",
                         "This character still uses the old memory, so other models can't be tried on it yet.")
    return found


def person_external_id(login_id: str, session: str, side: str, character_id: str) -> str:
    return f"{OWNER_TEST_PREFIX}{login_id}{playground_ids.TEST_PERSON_MARK}{session}:{side}:{character_id}"


async def sessions_of(tenant_id: str, login_id: str, character_id: str) -> dict[str, dict]:
    """{session: {side: person row}} of this login for this character, oldest first."""
    prefix = f"{OWNER_TEST_PREFIX}{login_id}{playground_ids.TEST_PERSON_MARK}"
    out: dict[str, dict] = {}
    for row in await store.list_setup_people(tenant_id, prefix):
        parts = row["external_user_id"][len(prefix):].split(":")
        if (row["external_user_id"].startswith(prefix) and len(parts) == 3 and parts[2] == character_id
                and parts[1] in playground_ids.SIDES):
            out.setdefault(parts[0], {})[parts[1]] = row
    return out


async def session_people(tenant_id: str, login_id: str, character_id: str, session: str) -> dict[str, dict]:
    """{side: person row} of one of this login's sessions, else 404."""
    found = (await sessions_of(tenant_id, login_id, character_id)).get(session)
    if not found:
        raise _not_found()
    return found


@contextmanager
def _hold(tenant_id: str, character_id: str, session: str, sides, *,
          run_key: str | None = None, ttl_seconds: float = DEFAULT_LEASE_TTL_SECONDS,
          owner_token: str | None = None):
    """One piece of work at a time on these sides across processes/servers. No await between the
    check and the lease claim, so nothing can start halfway."""
    agent_ids = [agent_id_of(character_id, session, s) for s in sides]
    keys = [(tenant_id, aid) for aid in agent_ids]
    if any(k in _RUNNING for k in keys):
        raise _busy()
    token = owner_token or secrets.token_hex(12)
    svc = release_b_bootstrap.services()
    jobs = getattr(svc, "jobs", None) if svc is not None else None
    leased = False
    if jobs is not None and hasattr(jobs, "acquire_playground_lease"):
        if not jobs.acquire_playground_lease(
            tenant_id, agent_ids, owner_token=token, run_key=run_key, ttl_seconds=ttl_seconds
        ):
            raise _busy()
        leased = True
    _RUNNING.update(keys)
    try:
        yield token
    finally:
        _RUNNING.difference_update(keys)
        if leased:
            try:
                jobs.release_playground_lease(tenant_id, agent_ids, owner_token=token)
            except Exception:
                logger.warning("test setup: failed to release playground lease")


@asynccontextmanager
async def async_renew_lease(
    jobs,
    tenant_id: str,
    agent_ids,
    *,
    owner_token: str,
    ttl_seconds: float = DEFAULT_LEASE_TTL_SECONDS,
):
    """Renew a Playground lease every ttl_seconds / 3 while an async Playground turn runs.

    Cancels cleanly in finally. If renewal returns False (or errors), cancels the wrapped task
    and raises LeaseLostError so the server aborts instead of double-executing.
    """
    agent_list = list(agent_ids)
    if jobs is None or not agent_list or not hasattr(jobs, "renew_playground_lease"):
        yield
        return
    interval = max(0.005, float(ttl_seconds) / 3.0)
    caller_task = asyncio.current_task()
    lost = False
    stop = asyncio.Event()

    async def _heartbeat() -> None:
        nonlocal lost
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=interval)
                return
            except asyncio.TimeoutError:
                pass
            try:
                ok = await asyncio.to_thread(
                    jobs.renew_playground_lease,
                    tenant_id,
                    agent_list,
                    owner_token=owner_token,
                    ttl_seconds=ttl_seconds,
                )
            except Exception:
                logger.warning("test setup: failed to renew playground lease", exc_info=True)
                ok = False
            if not ok:
                lost = True
                if caller_task is not None and not caller_task.done():
                    caller_task.cancel()
                return

    task = asyncio.create_task(_heartbeat())
    raised_lost = False
    try:
        yield
    except asyncio.CancelledError:
        if lost:
            if caller_task is not None and hasattr(caller_task, "uncancel"):
                caller_task.uncancel()
            raised_lost = True
            raise LeaseLostError() from None
        raise
    finally:
        stop.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        if lost and not raised_lost:
            raise LeaseLostError()


def mode_of(sides) -> str:
    return "single" if "s" in sides else "compare"


def agent_id_of(character_id: str, session: str, side: str) -> str:
    return playground_ids.test_agent_id(character_id, session, side)


def setup_of(row: AgentConfig) -> dict:
    return {"engine": row.engine, "writer_model_id": row.writer_model_id, "reply_model_id": row.reply_model_id,
            "reply_fallback_chain": list(row.reply_fallback_chain or [])}


def side_config(tenant_id: str, character_id: str, session: str, side: str) -> AgentConfig:
    row = _config_store().get_agent_config_internal(tenant_id, agent_id_of(character_id, session, side))
    if row is None:
        raise _not_found()
    return row


# --- choosing and saving a side ------------------------------------------------------------------

def _model_name(model_id: str) -> str:
    try:
        return catalog.get_model(model_id).display_name
    except Exception:
        return "That model" if model_id else "No model"


def _refuse_model(model_id: str, what: str) -> SetupError:
    return SetupError(422, "model_not_allowed",
                      f"{_model_name(model_id)} can't be used as the {what} model here. Pick another one.")


def check_choice(tenant_id: str, choice: dict) -> None:
    """Nothing is filled in or swapped: a missing or not-allowed pick is refused by name."""
    policy = _config_store().get_policy_internal(tenant_id)
    if policy is None:
        raise SetupError(409, "not_applicable", "No AI models have been allowed for this business yet.")
    if choice["engine"] not in policy.allowed_engines or choice["engine"] not in catalog.NEW_AGENT_ALLOWED_ENGINES:
        raise SetupError(422, "model_not_allowed", f"{config_changes.ENGINE_NAMES.get(choice['engine'], 'That memory system')} can't be used here.")
    fallbacks = choice.get("reply_fallback_chain") or []
    if fallbacks and not policy.allow_fallbacks:
        raise SetupError(422, "model_not_allowed", "Fallback reply models are not allowed for this business.")
    picks = [(choice["writer_model_id"], "memory writer", policy.allowed_writer_models, "can_write"),
             (choice["reply_model_id"], "reply", policy.allowed_reply_models, "can_reply")]
    picks += [(m, "fallback reply", policy.allowed_reply_models, "can_reply") for m in fallbacks]
    for model_id, what, allowed, flag in picks:
        try:
            entry = catalog.get_model(model_id)
        except Exception:
            raise _refuse_model(model_id, what) from None
        if model_id not in allowed or not getattr(entry, flag):
            raise _refuse_model(model_id, what)


def _overrides(base: AgentConfig, choice: dict) -> dict:
    """What a test row takes from `choice`, compared with the settings it starts from."""
    patch: dict = {}
    if choice["engine"] != base.engine:
        patch["engine"] = choice["engine"]
    if choice["writer_model_id"] != base.writer_model_id or base.writer_mode != "single":
        patch.update(writer_model_id=choice["writer_model_id"], writer_mode="single", specialised_writers=None,
                     writer_fallback_chain=[])
    if choice["reply_model_id"] != base.reply_model_id:
        patch["reply_model_id"] = choice["reply_model_id"]
    chain = list(choice.get("reply_fallback_chain") or [])
    if chain != list(base.reply_fallback_chain or []):
        patch["reply_fallback_chain"] = chain
    if choice.get("memory_extraction") is not None:
        from app.companion.agent_config import _extraction_from_dict
        mc = _extraction_from_dict(choice["memory_extraction"])
        mc.validate()
        patch["memory_extraction"] = mc.to_dict()
    if choice.get("memory_categories") is not None:
        from app.companion.agent_config import _categories_from_dict
        cat = _categories_from_dict(choice["memory_categories"])
        cat.validate()
        patch["memory_categories"] = cat.to_dict()
    if choice.get("retrieval_config") is not None:
        from app.companion.agent_config import _retrieval_from_dict
        ret = _retrieval_from_dict(choice["retrieval_config"])
        ret.validate()
        patch["retrieval_config"] = ret.to_dict()
    if choice.get("memory_decay") is not None:
        from app.companion.agent_config import _decay_from_dict
        dec = _decay_from_dict(choice["memory_decay"])
        dec.validate()
        patch["memory_decay"] = dec.to_dict()
    return patch


def _actor(ctx: dict):
    from app.routes.release_b_config import _tenant_actor
    return _tenant_actor(ctx)


def _plain(text) -> str:
    """Words from deeper layers, safe to show a customer."""
    return str(text).replace("Release B", "new memory").replace("Mem0 OSS", "Mem0 Native")


def _store_refusal(exc: Exception) -> SetupError:
    from app.routes.release_b_config import _handle_store_error
    found = _handle_store_error(exc)
    code = {403: "not_allowed", 409: "conflict", 422: "invalid_setup"}.get(found.status_code, "failed")
    return SetupError(found.status_code, code, _plain(found.detail))


def _create_row(ctx: dict, live: AgentConfig, test_id: str, choice: dict) -> None:
    data = {k: v for k, v in live.to_dict().items() if k not in _DROP}
    data.update(_overrides(live, choice))
    data.update(sharing_enabled=False, preset_id="custom")
    try:
        _config_store().create_agent_config(ctx["tenant_id"], test_id, _actor(ctx), overrides=data,
                                            language=live.language)
    except Exception as exc:
        logger.warning("test setup: settings not saved (%s)", type(exc).__name__)
        raise _store_refusal(exc) from exc


def _preflight(tenant_id: str, character_id: str, sides, setups: dict) -> AgentConfig:
    live = live_config(tenant_id, character_id)
    _services()
    if set(setups) != set(sides):
        raise SetupError(422, "invalid_setup", "Send one setup for single mode, or setups A and B to compare.")
    for side in sides:
        check_choice(tenant_id, setups[side])
    return live


async def create(ctx: dict, character_id: str, mode: str, setups: dict[str, dict],
                 *, replacing: str | None = None) -> str:
    """Saves the test rows and their test people; returns the session id. `replacing` is a session the
    caller erases once this one exists, so it does not count towards the limit. Older sessions make room
    only once this one exists, so a failure costs the owner nothing."""
    tenant, login = ctx["tenant_id"], ctx["user_id"]
    sides = SIDES_FOR[mode]
    live = await asyncio.to_thread(_preflight, tenant, character_id, sides, setups)
    session = secrets.token_hex(8)
    made: list[str] = []
    people: list[str] = []
    try:
        for side in sides:
            test_id = agent_id_of(character_id, session, side)
            await asyncio.to_thread(_create_row, ctx, live, test_id, setups[side])
            made.append(test_id)
        # The person rows are what make a session exist, so they come last.
        for side in sides:
            external_id = person_external_id(login, session, side, character_id)
            await store.find_or_create_end_user(tenant, external_id)
            people.append(external_id)
        await _make_room(tenant, login, character_id, {session, replacing})
    except Exception:
        for test_id in made:
            await asyncio.to_thread(_config_store().delete_agent_config, tenant, test_id)
        for external_id in people:
            await engine.forget_person(tenant, external_id)
        raise
    return session


# --- erase, reset --------------------------------------------------------------------------------

def _when(value) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


async def _make_room(tenant_id: str, login_id: str, character_id: str, not_counted: set) -> None:
    """For a new session: those older than 7 days go, then the oldest until there are at most three."""
    found = await sessions_of(tenant_id, login_id, character_id)
    for session in not_counted:
        found.pop(session, None)
    old_before = datetime.now(timezone.utc) - MAX_AGE
    kept = []
    for session, people in found.items():
        born = _when(next(iter(people.values())).get("first_seen_at"))
        if born is not None and born < old_before:
            await _erase_held(tenant_id, character_id, session, people)
        else:
            kept.append((session, people))
    for session, people in kept[:max(0, len(kept) - (MAX_SESSIONS - 1))]:
        await _erase_held(tenant_id, character_id, session, people)


async def _erase_agent(tenant_id: str, test_id: str) -> None:
    """One test row's memories, queued saves and settings. Never anything that is not a test id."""
    if not playground_ids.is_test_agent_id(test_id):
        raise ValueError("not a test setup's id")
    await asyncio.to_thread(_services().service.erase_agent, tenant_id, test_id)


async def _erase_sides(tenant_id: str, character_id: str, session: str, people: dict) -> None:
    """The caller holds the session (_hold)."""
    _services()
    for side in people:
        await _erase_agent(tenant_id, agent_id_of(character_id, session, side))
    for row in people.values():   # last, so a failure above leaves the session findable and erasable
        await engine.forget_person(tenant_id, row["external_user_id"])


async def _erase_held(tenant_id: str, character_id: str, session: str, people: dict) -> None:
    with _hold(tenant_id, character_id, session, people):
        await _erase_sides(tenant_id, character_id, session, people)


async def erase(ctx: dict, character_id: str, session: str) -> None:
    people = await session_people(ctx["tenant_id"], ctx["user_id"], character_id, session)
    await _erase_held(ctx["tenant_id"], character_id, session, people)


async def erase_all_for_character(tenant_id: str, character_id: str) -> None:
    """A character is being deleted: every login's test rows and test people for it go with it.
    Safe to repeat after a failure."""
    character_id = str(character_id)
    prefix = playground_ids.test_agent_prefix(character_id)
    from app.routes.release_b_config import config_store_if_any
    config = config_store_if_any()
    keys = await asyncio.to_thread(config.list_agent_keys) if config else []
    ids = [a for t, a in keys
           if t == tenant_id and a.startswith(prefix) and playground_ids.is_test_agent_id(a)]
    if not ids and release_b_bootstrap.services() is None:
        return   # nothing saved to erase, and nothing could have been made
    people = [r for r in await store.list_setup_people(tenant_id, OWNER_TEST_PREFIX)
              if r["external_user_id"].endswith(":" + character_id)]
    if not ids and not people:
        return
    _services()
    for test_id in ids:
        await _erase_agent(tenant_id, test_id)
    for row in people:
        await engine.forget_person(tenant_id, row["external_user_id"])


def _setups_of(tenant_id: str, character_id: str, session: str, sides) -> dict:
    live_config(tenant_id, character_id)
    setups = {s: setup_of(side_config(tenant_id, character_id, session, s)) for s in sides}
    for choice in setups.values():
        check_choice(tenant_id, choice)
    return setups


async def reset(ctx: dict, character_id: str, session: str) -> str:
    """The same setups again, with new ids and no memories. The new one is made first, so a failure
    leaves the old one as it was."""
    tenant = ctx["tenant_id"]
    people = await session_people(tenant, ctx["user_id"], character_id, session)
    with _hold(tenant, character_id, session, people):
        setups = await asyncio.to_thread(_setups_of, tenant, character_id, session, list(people))
        new_session = await create(ctx, character_id, mode_of(people), setups, replacing=session)
        await _erase_sides(tenant, character_id, session, people)
    return new_session


# --- change setup, new chat ----------------------------------------------------------------------

def _save_now(svc, owner: Owner) -> None:
    try:
        svc.service.run_once("playground-test", only=owner)
    except Exception as exc:
        logger.warning("test setup: save now failed (%s)", type(exc).__name__)


def _saving_state(tenant_id: str, test_id: str, end_user_id: str) -> str | None:
    """None when nothing is waiting to be saved; "retry" when a save is waiting out a failed try."""
    svc = _services()
    owner = Owner(tenant_id, test_id, end_user_id)
    if not (svc.jobs.pending_count(owner) or svc.jobs.is_being_saved(owner)):
        return None
    return "retry" if svc.jobs.has_waiting_retry(owner) else "saving"


async def _refuse_if_saving(tenant_id: str, test_id: str, end_user_id: str) -> None:
    """409 while this test person's memories are queued or being saved, and start saving them now so
    "try again in a moment" comes true (the same queued work, only without the batching wait)."""
    state = await asyncio.to_thread(_saving_state, tenant_id, test_id, end_user_id)
    if state is None:
        return
    if state == "retry":
        raise SetupError(409, "saving", "Still saving memories. A save failed and is waiting to be tried again, "
                                        "so this can take much longer. Reset works now.")
    task = asyncio.get_running_loop().create_task(
        asyncio.to_thread(_save_now, _services(), Owner(tenant_id, test_id, end_user_id)))
    _SAVING.add(task)
    task.add_done_callback(_SAVING.discard)
    raise SetupError(409, "saving", "Still saving memories. Try again in a moment.")


def _change_row(tenant_id: str, character_id: str, session: str, choice: dict) -> AgentConfig:
    live_config(tenant_id, character_id)
    check_choice(tenant_id, choice)
    return side_config(tenant_id, character_id, session, "s")


def _update_row(ctx: dict, row: AgentConfig, patch: dict) -> None:
    try:
        _config_store().update_agent_config(ctx["tenant_id"], row.agent_id, patch, _actor(ctx),
                                            expected_version=row.config_version)
    except Exception as exc:
        raise _store_refusal(exc) from exc


async def change(ctx: dict, character_id: str, session: str, choice: dict) -> tuple[str, str]:
    """Single mode only. Returns (session id, "kept" or "fresh")."""
    tenant = ctx["tenant_id"]
    people = await session_people(tenant, ctx["user_id"], character_id, session)
    if mode_of(people) != "single":
        raise SetupError(409, "not_applicable", "A comparison can't be changed. Start a fresh one.")
    with _hold(tenant, character_id, session, people):
        row = await asyncio.to_thread(_change_row, tenant, character_id, session, choice)
        if choice["engine"] != row.engine:
            new_session = await create(ctx, character_id, "single", {"s": choice}, replacing=session)
            await _erase_sides(tenant, character_id, session, people)
            return new_session, "fresh"
        patch = _overrides(row, choice)
        if patch.get("writer_model_id", row.writer_model_id) != row.writer_model_id:
            await _refuse_if_saving(tenant, row.agent_id, people["s"]["id"])
        if patch:
            patch["preset_id"] = "custom"
            await asyncio.to_thread(_update_row, ctx, row, patch)
    return session, "kept"


async def new_chat(ctx: dict, character_id: str, session: str) -> None:
    """The conversation goes; the test memories stay."""
    tenant = ctx["tenant_id"]
    people = await session_people(tenant, ctx["user_id"], character_id, session)
    with _hold(tenant, character_id, session, people):
        for side, row in people.items():
            await _refuse_if_saving(tenant, agent_id_of(character_id, session, side), row["id"])
        for row in people.values():
            await store.clear_test_chat(tenant, row["id"])


# --- what the screens show about a session -------------------------------------------------------

def plain_reasons(codes) -> list[str]:
    """Machine reason codes as plain words, each sentence once."""
    words = (("price", "One of these models has no price yet."),
             ("pricing", "One of these models has no price yet."),
             ("credential", "No AI key is set up for one of these models."),
             ("key", "No AI key is set up for one of these models."),
             ("route", "No AI key is set up for one of these models."),
             ("spend", "AI calls for this business are paused. Ask Anril to check the AI budget."),
             ("budget", "The AI budget is used up."),
             ("allow", "One of these models is not allowed for this business."),
             ("model", "One of these models can't be used right now."))
    out: list[str] = []
    for code in codes:
        text = next((w for part, w in words if part in str(code).lower()), "This setup can't run right now.")
        if text not in out:
            out.append(text)
    return out


def blocked_reasons(tenant_id: str, test_id: str) -> list[str]:
    """[] when this test row may run now."""
    runtime = _services().runtime
    try:
        eff = runtime.resolve_effective(tenant_id, {"id": test_id})
    except Exception as exc:
        logger.warning("test setup: could not resolve (%s)", type(exc).__name__)
        return plain_reasons(["unknown"])
    if eff is None:
        return plain_reasons(["unknown"])
    codes = list(eff.unavailable_reasons) if not eff.dispatch_allowed else []
    return plain_reasons(codes + list(runtime.spending_block(tenant_id)))


def _side_facts(tenant_id: str, character_id: str, session: str, side: str) -> tuple[AgentConfig, list[str]]:
    row = side_config(tenant_id, character_id, session, side)
    return row, blocked_reasons(tenant_id, row.agent_id)


async def view(tenant_id: str, character_id: str, session: str, people: dict) -> dict:
    """One session as the screens read it (SetupSession)."""
    sides, created = [], None
    for side in (s for s in playground_ids.SIDES if s in people):
        person = people[side]
        row, reasons = await asyncio.to_thread(_side_facts, tenant_id, character_id, session, side)
        messages = await store.recent_messages(tenant_id, character_id, person["id"], limit=200)
        created = created or person.get("first_seen_at") or str(row.updated_at)
        sides.append({"side": side, "setup": setup_of(row), "usable": not reasons, "reasons": reasons,
                      "turns": await store.count_replies(tenant_id, character_id, person["id"]),
                      "messages": [{"role": m["role"], "text": m["content"], "at": m.get("created_at")}
                                   for m in messages]})
    return {"id": session, "mode": mode_of(people), "created_at": _iso(created), "sides": sides}


def _iso(value) -> str:
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, timezone.utc).isoformat()
    return str(value or "")


async def session_view(ctx: dict, character_id: str, session: str) -> dict:
    people = await session_people(ctx["tenant_id"], ctx["user_id"], character_id, session)
    return await view(ctx["tenant_id"], character_id, session, people)


async def state(ctx: dict, companion: dict) -> dict:
    """GET: the live setup and this login's sessions, newest first."""
    tenant, character_id = ctx["tenant_id"], str(companion["id"])
    live = await asyncio.to_thread(live_config, tenant, character_id)
    _services()
    sessions = []
    for session, people in reversed(list((await sessions_of(tenant, ctx["user_id"], character_id)).items())):
        try:
            sessions.append(await view(tenant, character_id, session, people))
        except SetupError as exc:
            if exc.code != "not_found":   # a half-erased session is simply not listed
                raise
    return {"character": {"id": character_id, "name": companion.get("name") or ""},
            "live": {**setup_of(live), "embedding": live.embedding_model_id, "config_version": live.config_version,
                     "updated_at": _iso(live.updated_at) or None},
            "sessions": sessions}


# --- one test message ----------------------------------------------------------------------------

def _calls(tenant_id: str, test_id: str) -> list[dict]:
    """The ledger rows of one test id, newest first."""
    return _services().ledger.list_for_agent(tenant_id, test_id, limit=LEDGER_LIMIT)


def _ready(tenant_id: str, character_id: str, session: str, side: str) -> None:
    live_config(tenant_id, character_id)
    side_config(tenant_id, character_id, session, side)


def _used_since(tenant_id: str, test_id: str, before: set) -> list[dict]:
    used: list[dict] = []
    for row in reversed(_calls(tenant_id, test_id)):
        item = {"role": row["role"], "model": row["model_id"]}
        if row["reservation_id"] not in before and item not in used:
            used.append(item)
    return used


async def chat(ctx: dict, companion: dict, session: str, side: str, message: str, turn: int,
               reply_format=None, reply_language: str | None = None, *,
               run_key: str | None = None, lease_ttl_seconds: float = DEFAULT_LEASE_TTL_SECONDS) -> dict:
    """One message to one side. A turn already answered, or one still running, makes no model call."""
    tenant, character_id = ctx["tenant_id"], str(companion["id"])
    people = await session_people(tenant, ctx["user_id"], character_id, session)
    if side not in people:
        raise _not_found()
    person = people[side]
    test_id = agent_id_of(character_id, session, side)
    effective_run_key = run_key or f"pg-turn:{tenant}:{test_id}:{turn}"
    with _hold(tenant, character_id, session, (side,), run_key=effective_run_key,
               ttl_seconds=lease_ttl_seconds) as owner_token:
        svc = release_b_bootstrap.services()
        jobs = getattr(svc, "jobs", None) if svc is not None else None
        async with async_renew_lease(jobs, tenant, [test_id], owner_token=owner_token,
                                     ttl_seconds=lease_ttl_seconds):
            await asyncio.to_thread(_ready, tenant, character_id, session, side)
            if turn != await store.count_replies(tenant, character_id, person["id"]):
                raise SetupError(409, "already_answered", "That message was already answered. Refresh the page.")
            before = {r["reservation_id"] for r in await asyncio.to_thread(_calls, tenant, test_id)}
            overrides = playground.Overrides(test_agent_id=test_id)
            started, reply, problem, failed = time.monotonic(), None, None, False
            try:
                with playground.use(overrides):
                    reply = await engine.reply(character_id, tenant, person["external_user_id"], message, tools=[],
                                               reply_format=reply_format, reply_language=reply_language)
            except engine.ReleaseBNotAvailable as exc:
                failed = True
                logger.warning("test setup: not available (%s)", exc)
            except engine.CompanionPaused:
                raise SetupError(409, "not_applicable", "This character is paused.") from None
            except engine.CompanionBusy:
                raise _busy() from None
            except Exception as exc:
                failed = True
                logger.warning("test setup: reply failed (%s)", type(exc).__name__)
            took = int((time.monotonic() - started) * 1000)
            if failed or reply.message_id is None:   # the sorry line: nothing was saved
                reply = None
                reasons = await asyncio.to_thread(blocked_reasons, tenant, test_id)
                problem = (_plain(overrides.problem) if overrides.problem else " ".join(reasons)) or \
                    "This model did not answer. Try again."
            reply_dump = reply.model_dump(mode="json") if reply else None
            supplied_raw = [{"id": str(m.get("id") or ""), "text": m["text"],
                             "date": _iso(m.get("date")) or None, "score": m.get("score"),
                             **({"categories": list(m["categories"])} if m.get("categories") else {})}
                            for m in overrides.supplied_memories or []]
            annotated = match_used_memories(supplied_raw, str(getattr(reply, "text", "") or "") if reply else "")
            return {"reply": reply_dump, "problem": problem, "turn": turn,
                    "models_used": await asyncio.to_thread(_used_since, tenant, test_id, before), "latency_ms": took,
                    "supplied_memories": annotated}


# --- what a side saved and spent -----------------------------------------------------------------

def _cost_state(rows: list[dict]) -> str:
    states = {r["state"] for r in rows}
    if "unresolved" in states:
        return "unknown"
    return "pending" if "reserved" in states else "final"


def _usd(pico: int) -> float:
    return pico / UNITS_PER_USD


def _total_usd(rows: list[dict]) -> float | None:
    """The sum only when every row's cost is final; a partial sum is never shown."""
    if len(rows) >= LEDGER_LIMIT or _cost_state(rows) != "final":
        return None
    costs = [0 if r["state"] == "released_unbilled" else r["actual_pico"] for r in rows]
    return None if any(c is None for c in costs) else _usd(sum(costs))


def _tokens(rows: list[dict], *keys: str) -> int | None:
    """Sum of one token count; None when any call did not report it."""
    total, counted = 0, False
    for row in rows:
        if row["state"] == "released_unbilled":
            continue
        try:
            usage = json.loads(row["usage_json"] or "{}")
        except ValueError:
            return None
        value = next((usage[k] for k in keys if isinstance(usage.get(k), int)), None)
        if value is None:
            return None
        total, counted = total + value, True
    return total if counted else None


def _spend(rows: list[dict]) -> list[dict]:
    groups: dict[tuple, list[dict]] = {}
    for row in reversed(rows):
        groups.setdefault((row["role"], row["model_id"]), []).append(row)
    out = []
    for (role, model), mine in groups.items():
        took = [(r["updated_at"] - r["created_at"]) * 1000 for r in mine if r["state"] in ("settled", "overrun")]
        out.append({"role": role, "model": model, "calls": len(mine),
                    "input_tokens": _tokens(mine, "prompt_tokens", "input_tokens", "prompt_token_count",
                                            "embedding_tokens", "token_count"),
                    "output_tokens": None if role == "embedding" else   # it has no output
                    _tokens(mine, "completion_tokens", "output_tokens"),
                    "cost_usd": _total_usd(mine), "cost_state": _cost_state(mine),
                    "latency_ms": int(sum(took) / len(took)) if took else None})   # average per call
    return out


def _activity(tenant_id: str, character_id: str, session: str, side: str, user_id: str, asked: list[str]) -> dict:
    """`asked`: the ids of the test person's messages in the chat on screen."""
    row = side_config(tenant_id, character_id, session, side)
    svc = _services()
    owner = Owner(tenant_id, row.agent_id, user_id)
    records = svc.engines[row.engine].list_records(owner)
    queued = svc.jobs.unsaved_for_agent(tenant_id, row.agent_id, row.engine).get(user_id) or {}
    # "waiting" includes the parked (given up) ones; one test person per test id, so these are theirs.
    parked = sum(1 for job in svc.jobs.parked(tenant_id) if job["agent_id"] == row.agent_id)
    rows = _calls(tenant_id, row.agent_id)
    playground_rows = svc.ledger.list_for_agent(tenant_id, playground_ids.test_agent_prefix(character_id),
                                                prefix=True, limit=LEDGER_LIMIT)
    live_rows = svc.ledger.list_for_agent(tenant_id, character_id, limit=LEDGER_LIMIT)
    return {"side": side,
            "memories": [{"id": r.record_id, "text": r.text, "date": _iso(r.created_at) or None} for r in records],
            "saves": {"pending": max(0, queued.get("leased", 0) + queued.get("waiting", 0) - parked),
                      "failed": parked,
                      "completed": sum(1 for state in svc.jobs.turn_states(tenant_id, row.agent_id, asked).values()
                                       if state == "learned")},
            "spend": _spend(rows), "total_cost_usd": _total_usd(rows), "total_cost_state": _cost_state(rows),
            "totals": {"playground_usd": _total_usd(playground_rows), "live_usd": _total_usd(live_rows)}}


async def activity(ctx: dict, character_id: str, session: str, side: str) -> dict:
    tenant = ctx["tenant_id"]
    people = await session_people(tenant, ctx["user_id"], character_id, session)
    if side not in people:
        raise _not_found()
    person_id = people[side]["id"]
    asked = [str(m["id"]) for m in await store.recent_messages(tenant, character_id, person_id, limit=200)
             if m["role"] == "user"]
    return await asyncio.to_thread(_activity, tenant, character_id, session, side, person_id, asked)


# --- what a message might cost -------------------------------------------------------------------

INPUT_BYTES = 6000       # the chat and memories in one short message, on top of the character's instructions
WRITER_OUTPUT = 1000
ASSUMPTION = ("A rough figure for one short message, not a bill: the character's instructions plus about "
              "6,000 characters of chat and memories, the longest reply allowed, one memory save and one "
              "memory search. Real messages can cost less or more.")
NOTICE_WRITER = ("The memory writer changed. This test keeps the test memories it already has; earlier "
                 "messages are not read again.")
NOTICE_FRESH = "This test starts with no memories. Nothing is copied from real customers."
_STOPWORDS = frozenset({
    "the", "and", "for", "that", "this", "with", "you", "your", "are", "was", "were", "have", "has",
    "had", "not", "but", "from", "they", "their", "them", "been", "into", "about", "what", "when",
    "where", "will", "would", "can", "could", "should", "user", "also", "just", "very", "more",
})


def match_used_memories(supplied: list[dict], reply_text: str) -> list[dict]:
    """Annotate supplied memories with deterministic lexical-overlap hints against a reply.

    Never claims causal proof — `referenced` is strictly a surface-term overlap hint.
    """
    import re
    reply_tokens = {
        tok for tok in re.findall(r"[^\W_]{3,}", (reply_text or "").lower(), flags=re.UNICODE)
        if tok not in _STOPWORDS
    }
    out: list[dict] = []
    for item in supplied or []:
        text = str(item.get("text") or "")
        mem_tokens = [
            tok for tok in re.findall(r"[^\W_]{3,}", text.lower(), flags=re.UNICODE)
            if tok not in _STOPWORDS
        ]
        matched = sorted({tok for tok in mem_tokens if tok in reply_tokens})
        out.append({
            **item,
            "referenced": bool(matched),
            "matched_terms": matched[:8],
            "usage_evidence": "lexical_hint" if matched else "included_only",
        })
    return out


async def search_setup_memories(
    ctx: dict,
    character_id: str,
    session: str,
    side: str,
    *,
    query: str,
    max_results: int = 8,
    min_relevance: float = 0.0,
    hybrid_enabled: bool = False,
    hybrid_semantic_weight: float = 0.7,
    rerank_enabled: bool = False,
    cross_language_enabled: bool = False,
    latest_valid_only: bool = False,
    decay_enabled: bool = False,
    categories: list[str] | None = None,
) -> dict:
    """Zero-cost local search over one isolated Playground setup side's memories.

    Applies deterministic Phase 4 classification, lexical/hybrid scoring, reranking,
    decay, and latest-valid filtering without calling any paid API or touching live customers.
    """
    from app.companion.release_b_engines import retrieval_plus
    from app.companion.release_b_engines.contract import RetrievedItem

    tenant = ctx["tenant_id"]
    people = await session_people(tenant, ctx["user_id"], character_id, session)
    if side not in people:
        raise _not_found()
    row = await asyncio.to_thread(side_config, tenant, character_id, session, side)
    svc = _services()
    owner = Owner(tenant, row.agent_id, people[side]["id"])
    records = await asyncio.to_thread(svc.engines[row.engine].list_records, owner)
    now = datetime.now(timezone.utc)
    if latest_valid_only:
        outdated_ids = {r.record_id for r in records if r.partially_outdated}
    else:
        outdated_ids = set()
    candidates = [
        RetrievedItem(
            record_id=rec.record_id,
            text=rec.text,
            score=(
                1.0
                if not query.strip()
                else round(retrieval_plus.lexical_score(query, rec.text, cross_language=cross_language_enabled), 4)
            ),
            created_at=rec.said_at or rec.created_at,
            categories=tuple(retrieval_plus.classify_memory(rec.text, custom_categories=())),
        )
        for rec in records
    ]
    if query.strip():
        candidates = [c for c in candidates if float(c.score or 0.0) > 0.0]
    ranked, diag = retrieval_plus.rerank_items(
        query,
        candidates,
        now=now,
        hybrid_enabled=False,   # local word search has no embeddings; avoid weighting a no-op
        hybrid_semantic_weight=hybrid_semantic_weight,
        rerank_enabled=rerank_enabled,
        cross_language_enabled=cross_language_enabled,
        min_relevance=min_relevance if query.strip() else 0.0,
        max_results=max(1, min(50, int(max_results))),
        latest_valid_only=latest_valid_only,
        filter_categories=categories or (),
        decay_enabled=decay_enabled,
        partially_outdated_ids=outdated_ids,
    )
    return {
        "side": side,
        "query": query,
        "mode": "local_word_search",
        "semantic_available": False,
        "note": "Local isolated search (0 AI calls). Semantic embedding scores are only computed during live replies.",
        "total_stored": len(records),
        "diagnostics": diag,
        "results": [
            {
                "id": item.record_id,
                "text": item.text,
                "score": round(float(item.final_score), 4),
                "date": _iso(item.created_at) or None,
                "categories": list(item.categories),
            }
            for item in ranked
        ],
    }


NOTICE_HELD = ("Playground spending holds stay separate from production customer chats: if a provider gives no "
               "final cost for a test call, this test session can pause until Anril checks it.")


def _price(model_id: str, role: str) -> tuple[float | None, float | None]:
    if role == "embedding":
        per_1m = catalog.embedding_usd_per_1m()
        return (None if per_1m is None else float(per_1m)), None
    try:
        found = catalog.price_at(catalog.get_model(model_id))
    except Exception:
        found = None
    return found if found else (None, None)


def _role_estimate(role: str, model_id: str, text: str, max_output: int) -> dict:
    rate_in, rate_out = _price(model_id, role)
    try:
        usd = _usd(reservation_bound_pico(model_id, role=role, input_text=text, max_output_tokens=max_output))
    except ProviderCallBlocked:
        usd = None
    return {"role": role, "model": model_id, "input_per_million_usd": rate_in,
            "output_per_million_usd": rate_out, "estimated_usd": usd}


def _sum(values: list[float | None]) -> float | None:
    return None if any(v is None for v in values) else sum(values)


def _writer_changed(tenant_id: str, row: AgentConfig) -> bool:
    """True when a memory was written by another writer than the one now picked."""
    return any(c["role"] == "writer" and c["model_id"] != row.writer_model_id
               for c in _calls(tenant_id, row.agent_id))


def _priced_sides(tenant_id: str, character_id: str, session: str, present, text: str) -> tuple[list, dict]:
    sides, rows = [], {}
    for side in (s for s in playground_ids.SIDES if s in present):
        row = rows[side] = side_config(tenant_id, character_id, session, side)
        roles = [_role_estimate("reply", row.reply_model_id, text, REPLY_MAX_OUTPUT_TOKENS),
                 _role_estimate("writer", row.writer_model_id, text, WRITER_OUTPUT),
                 _role_estimate("embedding", row.embedding_model_id, "x" * INPUT_BYTES, 0)]
        sides.append({"side": side, "roles": roles, "total_usd": _sum([r["estimated_usd"] for r in roles])})
    return sides, rows


def _history(tenant_id: str, rows: dict) -> tuple[bool, bool]:
    """(a memory was written by another writer than the one picked now, any call was ever made)."""
    return (any(_writer_changed(tenant_id, row) for row in rows.values()),
            any(_calls(tenant_id, row.agent_id) for row in rows.values()))


async def estimate(ctx: dict, companion: dict, session: str, *, writer_changed: bool = False) -> dict:
    tenant, character_id = ctx["tenant_id"], str(companion["id"])
    people = await session_people(tenant, ctx["user_id"], character_id, session)
    text = json.dumps(companion.get("card") or {}, ensure_ascii=False) + "x" * INPUT_BYTES
    sides, rows = await asyncio.to_thread(_priced_sides, tenant, character_id, session, list(people), text)
    changed, called = await asyncio.to_thread(_history, tenant, rows)
    notices = []
    if writer_changed or changed:
        notices.append(NOTICE_WRITER)
    else:
        turns = [await store.count_replies(tenant, character_id, p["id"]) for p in people.values()]
        if not any(turns) and not called:
            notices.append(NOTICE_FRESH)
    notices.append("Both setups use your AI budget." if len(sides) > 1 else "Test messages use your AI budget.")
    notices.append(NOTICE_HELD)
    return {"setups": len(sides), "total_usd": _sum([s["total_usd"] for s in sides]), "sides": sides,
            "assumption": ASSUMPTION, "notices": notices}
