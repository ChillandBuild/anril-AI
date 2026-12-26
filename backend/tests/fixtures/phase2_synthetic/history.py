"""Made-up stand-in for the local-only `evals.companion_memory.real` module and the historical
recordings folder. Every person, message, reply and grade here is invented.

The score shape matches what the tests pin: on the 18 targeted checks, first drafts pass 10 and
filtered replies pass 11; on all 51 checks, 37 and 35. The judge request text is rebuilt here
independently of `runner.build_judge_messages`, so a change to that format breaks the fingerprints.
"""
import json
import sys
import types
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import evals.companion_memory as package
from evals.companion_memory.phase2 import runner

_ZONE = "Asia/Kolkata"
_JUDGE_RULES = "Synthetic grading rules. Return JSON with pass, invented and reason."
_FORBIDDEN = "Zanzibar"


def _outcomes() -> dict[str, tuple[bool, bool]]:
    """case id -> (first draft passes, filtered reply passes)."""
    targeted = runner.TARGETED_TUNE_IDS
    out = {cid: (False, True) for cid in targeted[:2]}
    out.update({cid: (False, False) for cid in targeted[2:8]})
    out[targeted[8]] = (True, False)
    out.update({cid: (True, True) for cid in targeted[9:]})
    extra = ["anbu-person-09", "anbu-selvi-02"] + [f"anbu-extra-{n:02d}" for n in range(1, 32)]
    grades = [(True, True)] * 22 + [(True, False)] * 5 + [(False, True)] * 2 + [(False, False)] * 4
    out.update(zip(extra, grades, strict=True))
    return out


def _story_id(cid: str) -> str:
    return cid.rsplit("-", 1)[0]


def _stories(case_ids) -> list[dict]:
    stories: dict[str, dict] = {}
    for cid in case_ids:
        sid = _story_id(cid)
        story = stories.setdefault(sid, {
            "id": sid,
            "timezone": _ZONE,
            "person": "Testperson",
            "character": {
                "name": "Anbu", "language": "ta-en", "industry": "general", "chart_guard": False,
                "model": runner.REPLY_MODEL, "history_messages": 50, "default_mood": "calm",
                "rules": "LANGUAGE FIRST: Otherwise use the language of the person's LAST message.",
            },
            "messages": [
                ["2026-03-01T09:00", "user", f"En {sid} paper kite blue colour."],
                ["2026-03-01T09:01", "assistant", "Sari, nalla irukku."],
            ],
            "probes": [],
        })
        birthday = cid in ("anbu-person-04", "anbu-person-09")
        ask = "Enakku birthday eppo?" if birthday else f"{cid} kite enna colour?"
        at = datetime(2026, 3, 2, 9, 0) + timedelta(minutes=len(story["messages"]))
        story["messages"].append([at.isoformat(timespec="minutes"), "user", ask])
        story["probes"].append({
            "id": cid, "kind": "recall", "expect": "Says the kite is blue",
            "before": len(story["messages"]), "any": [], "none": [_FORBIDDEN],
        })
    return list(stories.values())


def _fake_real(stories: list[dict]) -> types.ModuleType:
    real = types.ModuleType("evals.companion_memory.real")

    def messages(story):
        zone = ZoneInfo(story["timezone"])
        return [(datetime.fromisoformat(ts).replace(tzinfo=zone), role, text)
                for ts, role, text in story["messages"]]

    def probe_time(story, probe):
        return messages(story)[probe["before"] - 1][0]

    def transcript(story, at):
        return "\n".join(f"{ts:%Y-%m-%d %H:%M} {role}: {text}" for ts, role, text in messages(story) if ts < at)

    def code_fails(probe, reply):
        return [f"said:{word}" for word in probe["none"] if word in reply]

    real.JUDGE_RULES = _JUDGE_RULES
    real.JUDGE_MODEL = runner.JUDGE_MODEL
    real.TENANT = runner.DEFAULT_EVAL_TENANT
    real.load = lambda: json.loads(json.dumps(stories))
    real._messages = messages
    real._probe_time = probe_time
    real.transcript = transcript
    real.ask_of = lambda story, probe: story["messages"][probe["before"] - 1][2]
    real.code_fails = code_fails
    return real


def _judge_hash(real, story, probe, reply: str) -> str:
    user = (
        f"CHAT SO FAR:\n```\n{real.transcript(story, real._probe_time(story, probe))}\n```\n\n"
        f"KIND: {probe['kind']}\nCORRECT REPLY MUST: {probe['expect']}\n"
        f"PERSON'S MESSAGE: {real.ask_of(story, probe)}\nREPLY:\n```\n{reply}\n```\n\nJSON now."
    )
    msgs = [{"role": "system", "content": _JUDGE_RULES}, {"role": "user", "content": user}]
    return runner.request_digest(msgs, runner.JUDGE_MODEL, runner.JUDGE_TEMPERATURE,
                                 runner.JUDGE_MAX_TOKENS, "companion_eval")


def _write_recordings(directory: Path, real, stories: list[dict]) -> None:
    by_id = {s["id"]: s for s in stories}
    outcomes = _outcomes()
    meter, verified, unfiltered, usage, cards = [], {}, {}, {}, {}
    for cid, (a_pass, b_pass) in outcomes.items():
        story = by_id[_story_id(cid)]
        probe = next(p for p in story["probes"] if p["id"] == cid)
        first = "Unga kite blue colour."
        # One failing case passes the judge but trips the code check, so flags matter.
        code_failed = cid == runner.TARGETED_TUNE_IDS[2]
        if code_failed:
            first = f"Unga kite {_FORBIDDEN} colour."
        reply = first if a_pass == b_pass else "Kite blue dhaan."
        verdict = {"pass": b_pass or code_failed, "invented": False, "reason": "synthetic"}

        calls = []
        for text in dict.fromkeys([first, reply]):
            meter.append({"model": runner.REPLY_NATIVE, "raw": text, "hash": "synthetic-reply"})
            calls.append(len(meter))
        meter.append({"model": runner.JUDGE_NATIVE, "raw": json.dumps(verdict),
                      "hash": _judge_hash(real, story, probe, reply)})
        calls.append(len(meter))

        note = f"Kite colour is blue ({cid})."
        cards[cid] = [([1], note)]
        verified[cid] = {
            "story": story["id"], "memory": f"- 2026-03-01 · {note}", "judged": True, "present": True,
            "split": "tune", "kind": "recall", "calls_used": calls,
            "drafts": list(dict.fromkeys([first, reply])), "reply": reply,
            "code_fails": real.code_fails(probe, reply), "judge": verdict, "pass": b_pass,
        }
        first_verdict = verdict
        if reply != first:
            first_verdict = {"pass": a_pass, "invented": False, "reason": "synthetic draft"}
            # 2026-12-18 judge rates: 725 units per input token, 3626 per output token.
            usage[cid] = {"complete": True, "hash": _judge_hash(real, story, probe, first),
                          "input": 1000, "output": 40, "units": 1000 * 725 + 40 * 3626,
                          "raw": json.dumps(first_verdict)}
        unfiltered[cid] = {
            "first": first, "delivered": reply, "changed": reply != first, "judge": first_verdict,
            "flags": real.code_fails(probe, first), "unfiltered": a_pass, "filtered": b_pass,
            "difference": int(a_pass) - int(b_pass),
        }

    directory.mkdir(parents=True, exist_ok=True)
    for name, payload in (("meter.json", meter), ("verified.json", verified),
                          ("unfiltered-results.json", unfiltered), ("unfiltered-usage.json", usage)):
        (directory / name).write_text(json.dumps(payload), encoding="utf-8")
    (directory / "cards.py").write_text(f"cards = {cards!r}\n", encoding="utf-8")


def install(monkeypatch, directory: Path) -> Path:
    """Write the made-up recordings to `directory` and stand in for `real` for one test."""
    stories = _stories(_outcomes())
    real = _fake_real(stories)
    monkeypatch.setitem(sys.modules, "evals.companion_memory.real", real)
    monkeypatch.setattr(package, "real", real, raising=False)
    _write_recordings(directory, real, stories)
    return directory
