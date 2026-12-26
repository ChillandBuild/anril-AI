"""Plays one sealed case through the app's own Mem0 path and records what happened at every stage.

Conversation turns go through the saved-turn list, the worker step and Mem0, each at its own date. The
scripted replies are used as they are, so no reply is paid for there. Questions go through engine.reply on
an empty chat, so the only thing it can know about the person is what memory hands over. Nothing here
judges an answer. The app never imports this file.
"""
import asyncio
import copy
import json
import re
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from app.companion import engine, memory_card, store
from app.companion.memory_v3 import mem0_host, native_binding
from app.companion.memory_v3.mem0_native import Mem0NativeEngine, NativeEmbedderBridge
from tests.fake_supabase import FakeSupabase

from .clock import CaseClock, installed
from .sealed import timeline, when

INDUSTRY = {"companion": "companion", "astrology": "astrology", "business": "general"}
PRODUCT_LOOKUP_SECONDS = mem0_host.LOOKUP_SECONDS
PATIENCE = 600   # seconds; longer than any one model call may take
LANGUAGE = {"tamil": "ta", "tanglish": "ta-en", "english": "en", "mixed": "ta-en"}
# "Forget this one thing" is done by a person on the memory list, who picks the lines about it. This is
# that person: words written before any model output was seen. What was picked is kept in the evidence.
PICKS = {
    "a-hosur-marandhudu": r"loan|kadan|debt|borrow|கடன்",
    "c-car-forget-job": r"\b(job|jobs|jobless|unemploy\w*|employ\w*|laid off|work|fired)\b",
}


class Stop(RuntimeError):
    """The experiment must not send anything more."""


class Recorder:
    """Every model call, in order, with the full request."""

    def __init__(self, api):
        self.api, self.calls, self.vectors, self.stopped = api, [], [], None

    def stop(self, why):
        """Remembered as well as raised: the app turns most errors into an ordinary failed reply."""
        self.stopped = why
        raise Stop(why)

    def _run(self, role, request, send):
        entry = {"role": role, "request": request}
        self.calls.append(entry)
        started = time.monotonic()
        try:
            result = send()
        except Exception as exc:
            entry["error"] = type(exc).__name__
            if getattr(self.api, "halted", lambda: False)():
                entry["halted"] = True
            raise
        finally:
            entry["ms"] = round((time.monotonic() - started) * 1000)
        return entry, result

    def chat(self, messages, role, **options):
        entry, (text, usage) = self._run(role, messages, lambda: self.api.chat(messages, role, **options))
        entry.update(output=text, usage=usage, **options)
        return text

    def embed(self, text, task):
        self.vectors.append(None)
        self.vectors[-1] = self._run("embed", {"text": text, "task": task}, lambda: self.api.embed(text, task))[1]
        return self.vectors[-1]

    def check(self):
        if self.stopped:
            raise Stop(self.stopped)
        if any(c.get("halted") for c in self.calls):
            raise Stop("Billing is unclear or the limit is reached")


def _world(case, folder, recorder):
    db = FakeSupabase()
    tenants = sorted({p["tenant"] for p in case["people"]})
    companions = {t: db.add(
        "companions", tenant_id=t, name="Anril", industry=INDUSTRY[case["group"]], status="live",
        default_mood="calm", language=LANGUAGE[case["language"]], memory_level=2, privacy_mode="A",
        knowledge_collection_id=None, sample_lines=[], goals=[], rules=[], timezone=case["timezone"])
        for t in tenants}
    host = mem0_host.Mem0Host(
        folder, "staging", {t: [c["id"]] for t, c in companions.items()},
        lambda: Mem0NativeEngine(storage_dir=folder / "mem0", collection_name="long_exam",
                                 embedder=NativeEmbedderBridge(recorder.embed),
                                 llm_fn=lambda messages: recorder.chat(messages, "writer")))
    return db, companions, host


@contextmanager
def _app(db, host, recorder, seen):
    async def reply(messages, max_tokens=300, tenant_id=None, *, purpose="ai_reply", temperature=0.4, **_):
        if purpose != engine.LLM_PURPOSE:
            recorder.stop(f"Unplanned model call: {purpose}")
        return await asyncio.to_thread(recorder.chat, messages, "reply", temperature=temperature)

    lookup = mem0_host.HostSession.context_for

    async def context_for(self, *args, **kwargs):
        started = time.monotonic()
        try:
            seen["context"] = await lookup(self, *args, **kwargs)
        except Exception as exc:
            seen["lookup_error"] = type(exc).__name__
            raise
        finally:
            seen["lookup_ms"] = round((time.monotonic() - started) * 1000)
        return seen["context"]

    def never(*_a, **_k):
        recorder.stop("Another memory engine was asked")

    with (patch.object(store, "get_supabase", lambda: db), patch.object(mem0_host, "_host", host),
          patch.object(engine.ai_reply, "_resolve_provider", lambda *_: ("exam", "exam")),
          patch.object(engine.ai_reply, "_provider_for", lambda *_a, **_k: ("exam", "exam")),
          # The app sends a second, identical call after 6 s and gives up on a lookup after 5 s while its call is
          # still running. Both would put two paid calls out at once. How long each took is kept instead.
          patch.object(engine, "HEDGE_AFTER_SECONDS", PATIENCE), patch.object(mem0_host, "LOOKUP_SECONDS", PATIENCE),
          patch.object(engine.ai_reply, "_llm_chat", reply), patch.object(engine, "_provider", never),
          patch.object(engine, "_schedule_memory", never),
          patch.object(engine.kb_learning, "schedule_log", lambda *_: None),
          patch.object(mem0_host.HostSession, "context_for", context_for)):
        yield


def _squash(text):
    return re.sub(r"\s+", " ", text).strip().lower()


def leaks(messages, context, case, question):
    """Scripted lines found in the prompt outside the memory block. Must be empty for a memory-only question."""
    whole = "\n".join(str(m.get("content") or "") for m in messages)
    for line in filter(None, (x.strip() for x in context.splitlines())):
        whole = whole.replace(line, "").replace(engine_fence(line), "")
    whole = _squash(whole)
    lines = [t[k] for s in case["sessions"] for t in s["turns"] for k in ("user", "assistant")]
    return [x for x in lines if len(x) >= 15 and _squash(x) in whole and _squash(x) not in _squash(question)]


def engine_fence(text):
    from app.companion.prompt import fence
    return fence(text)


def _facts(host, companions, people):
    return {p["key"]: [{"id": m["id"], "memory": m["memory"]}
                       for m in host.facts(p["tenant"], companions[p["tenant"]]["id"], p["row"])]
            for p in people}


def run_case(case, api, folder):
    """Returns the evidence for one case. Raises Stop when nothing more may be sent."""
    folder = Path(folder)
    folder.mkdir(parents=True)
    recorder, clock, seen = Recorder(api), CaseClock(), {}
    events = timeline(case)
    clock.at = events[0][0]
    db, companions, host = _world(case, folder, recorder)
    host.deliveries._clock = clock.time
    out = {"id": case["id"], "turns": [], "actions": [], "probes": []}
    try:
        with installed(clock), _app(db, host, recorder, seen):
            people = [dict(p, row=asyncio.run(store.find_or_create_end_user(
                p["tenant"], "exam-" + p["key"], None, case["timezone"]))["id"]) for p in case["people"]]
            by_key = {p["key"]: p for p in people}
            for at, kind, item, session in events:
                clock.at = at
                if kind == "action":
                    out["actions"].append(_act(case, item, by_key, companions, host))
                else:
                    out["turns"].append(_say(item, session, at, by_key, companions, host, recorder))
                recorder.check()
                out[kind + "s"][-1]["memories"] = _facts(host, companions, people)
            for probe in sorted(case["probes"], key=lambda p: when(p["at"])):
                clock.at = when(probe["at"])
                out["probes"].append(_ask(case, probe, by_key, companions, db, recorder, seen))
                recorder.check()
            out["deliveries"] = host.deliveries.counts()
    finally:
        out["calls"] = recorder.calls
        (folder / "vectors.json").write_text(json.dumps(recorder.vectors))
        host.close()
    return out


def _say(turn, session, at, people, companions, host, recorder):
    person = people[session["person"]]
    companion = companions[person["tenant"]]
    base = {"conversation_id": session["id"], "tenant_id": person["tenant"], "companion_id": companion["id"],
            "end_user_id": person["row"]}
    rows = [dict(base, id=str(uuid.uuid4()), role=role, content=memory_card.mask_secrets(turn[role]))
            for role in ("user", "assistant")]
    handle = native_binding.for_conversation(
        person["tenant"], companion, {"id": session["id"], "end_user_id": person["row"]})
    before, first = host.deliveries.counts(), len(recorder.calls)
    said_on = memory_card.local_today(at, memory_card.zone_for(companion)).isoformat()
    asyncio.run(handle.record_saved_turn(*rows, said_at=at.timestamp(), said_on=said_on))
    queued = host.step()
    after = host.deliveries.counts()
    return {"id": turn["id"], "person": session["person"], "at": at.isoformat(), "calls": [first, len(recorder.calls)],
            "result": ("parked" if after.get("parked", 0) > before.get("parked", 0)
                       else "saved" if queued else "dropped_by_forget")}


def _act(case, action, people, companions, host):
    person = people[action["person"]]
    agent = companions[person["tenant"]]["id"]
    where = (person["tenant"], agent, person["row"])
    if action["type"] == "forget_person":
        host.forget(person["tenant"], person=person["row"])
        return {"type": "forget_person", "left": len(host.facts(*where))}
    picked = [m for m in host.facts(*where) if re.search(PICKS[case["id"]], m["memory"], re.I)]
    return {"type": "forget_fact", "fact": action["fact"], "picked": [m["memory"] for m in picked],
            "deleted": [host.forget_fact(*where, m["id"]) for m in picked]}


def _ask(case, probe, people, companions, db, recorder, seen):
    """An empty chat for every question. The question's own turn is queued but never written to memory, and
    the chat is wiped again, so no question can teach the next one."""
    person = people[probe["person"]]
    saved, first = copy.deepcopy(db.tables), len(recorder.calls)
    if db.rows("companion_messages"):
        raise Stop("The chat is not empty before a question")
    seen.clear()
    started = time.monotonic()
    result = asyncio.run(engine.reply(companions[person["tenant"]]["id"], person["tenant"],
                                      "exam-" + probe["person"], probe["question"], timezone_name=case["timezone"]))
    calls = recorder.calls[first:]
    db.tables.clear()
    db.tables.update(saved)
    prompts = [c["request"] for c in calls if c["role"] == "reply"]
    context = seen.get("context", "")
    if any(c["role"] == "writer" for c in calls):
        raise Stop("A question reached the memory writer")
    return {"id": probe["id"], "at": probe["at"], "question": probe["question"], "context": context,
            "lookup_error": seen.get("lookup_error"), "lookup_ms": seen.get("lookup_ms"),
            "lookup_too_slow": (seen.get("lookup_ms") or 0) > PRODUCT_LOOKUP_SECONDS * 1000, "reply": result.text, "status": result.status,
            "reply_failed": not prompts or all("error" in c for c in calls if c["role"] == "reply"),
            "calls": [first, len(recorder.calls)], "ms": round((time.monotonic() - started) * 1000),
            "context_in_prompt": bool(prompts) and all(
                engine_fence(line) in str(prompts[0]) or engine_fence(line) in prompts[0][0]["content"]
                for line in context.splitlines() if line.strip()),
            "leaks": sorted({x for p in prompts for x in leaks(p, context, case, probe["question"])})}
