"""Re-run refined replies from a finished Mem0 run's saved snapshots: no memory writes, replies only.

    --check   rebuild every prompt and diff it against the source run's prompts (offline, free)
    (none)    full offline dry run with a fake model; writes to <out>-dry
    --live    real Gemini calls; the key comes only from GEMINI_API_KEY (see mem0_refined_launch.py)

Run from backend/ with the Mem0 venv, e.g.
    PYTHONPATH=$PWD .venv-mem0/bin/python -m evals.companion_memory.mem0_refined_rerun --check
Resumable: a stopped --live run keeps its replies and starts a new ledger file; the cap covers all of them.
"""
from __future__ import annotations

import argparse
import collections
import dataclasses
import difflib
import hashlib
import json
import os
import socket
import time
from pathlib import Path
from zoneinfo import ZoneInfo

from . import five_way_runner as f
from . import mem0_refined as m
from .phase2 import runner as p

RESULTS = Path(__file__).parent / "results" / "private"
MODEL = "google/gemini-3.8-flash"
TRANSIENT = ("HTTP 503", "HTTP 429", "HTTP 500")


def load_source(name):
    run = RESULTS / name
    return (run, json.loads((run / "snapshots.json").read_text()), json.loads((run / "replies.json").read_text()),
            {x["id"]: x for x in json.loads((run / "blind.json").read_text())})


def build(k, snap, blind, stories):
    """Same inputs as the source run: the check's story, cutoff and the frozen Mem0 snapshot."""
    story = stories[ord(k[0]) - 65]
    msgs = f._flatten_story_messages(story)
    if "cutoff" in snap:  # stores rebuilt inside the source run saved their own cutoff
        cutoff = snap["cutoff"]
    else:
        check = next(x for x in story["probes"] if x["id"] == snap["case_id"])
        cutoff = f._probe_prefix_end(check, len(msgs))
    zone = ZoneInfo(story["timezone"])
    assert snap["query"] == blind["question"]
    q = m.prepare_reply(msgs[:cutoff], [tuple(x) for x in snap["stored"]], snap["selected"], snap["query"],
                        zone, m.probe_time(msgs, cutoff, zone).date(), name=story["character"]["name"])
    assert blind["criteria"] not in json.dumps(q.messages, ensure_ascii=False), "grading criteria leaked into prompt"
    return q


def prompt_diff(old, new):
    if len(old) != len(new):
        return ["<different message count>"]
    return [line for a, b in zip(old, new) if a != b
            for line in difflib.unified_diff(a["content"].splitlines(), b["content"].splitlines(), lineterm="", n=0)
            if line[:1] in "+-" and line[:3] not in ("+++", "---")]


def retrying(transport):
    def chat(messages, model, temperature, max_tokens):
        for wait in (20, 40, 80, 160, 300, None):  # provider overload only; anything else fails at once
            try:
                return transport(messages, model, temperature, max_tokens)
            except Exception as exc:
                transient = "Timeout" in type(exc).__name__ or any(c in str(exc) for c in TRANSIENT)
                if wait is None or not transient:
                    raise
                print("  retry after", wait, "s:", str(exc)[-40:], flush=True)
                time.sleep(wait)
    return chat


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default="mem0-refined-28-0466fb58")
    ap.add_argument("--out", default="mem0-refined-28-fixA2")
    ap.add_argument("--cap", type=float, default=10.0, help="rupees, across every attempt")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    run, snaps, old, blind = load_source(args.source)
    stories = f.load_stories()
    prepared = {k: build(k, snaps[k], blind[k], stories) for k in old}  # fail before any call
    if args.check:
        for k, q in prepared.items():
            d = prompt_diff(old[k]["prompt"]["messages"], q.messages)
            print(k, f"safety_check={q.safety_check} owner={q.unresolved_owner}", "" if d else "IDENTICAL")
            for line in d:
                print("   ", line[:170])
        return
    out = RESULTS / (args.out if args.live else args.out + "-dry")
    out.mkdir(mode=0o700, exist_ok=True)
    attempt, prior = 1, 0.0
    if args.live:
        assert not (out / "complete").exists(), "already finished"
        ledgers = list(out.glob("ledger*.json"))
        attempt += len(ledgers)
        prior = sum(r["units"] for g in ledgers for r in json.loads(g.read_text())) / 1e7
        assert prior < args.cap, "cap already used"
        chat = retrying(f.make_live_gemini_chat_transport(os.environ.pop("GEMINI_API_KEY")))
    else:
        def deny(*a, **k):
            raise RuntimeError("offline")
        socket.socket.connect = socket.socket.connect_ex = socket.create_connection = deny

        def chat(messages, model, temperature, max_tokens):
            return "Naan inga irukken.", 10, 5, model
    ledger = f.FiveWayLedger(cap_inr=args.cap - prior, ledger_path=out / f"ledger-{attempt}.json" if args.live else None)
    ledger.assert_no_unresolved()
    gw = f.GuardedGateway(ledger=ledger, tenant_id=p.DEFAULT_EVAL_TENANT, llm_transport=chat,
                          embed_transport=f.make_mock_transports()[1])

    def save(name, obj):
        (out / name).write_text(json.dumps(obj, ensure_ascii=False, indent=1))
        os.chmod(out / name, 0o600)

    save("selection.json", dict(source_run=args.source, model=MODEL, temperature=0.5, max_tokens=700, cap=args.cap,
                                code_sha=hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest()))
    replies = json.loads((out / "replies.json").read_text()) if args.live and (out / "replies.json").exists() else {}
    steps_seen = collections.Counter(s for r in replies.values() for s in r["steps"])
    print("attempt", attempt, "resuming with", len(replies), "done; prior spend", round(prior, 3), flush=True)
    for k, q in prepared.items():
        if k in replies:
            continue

        def call(messages, purpose):
            time.sleep(4.5 if args.live else 0)
            return gw.chat(case_id=k, kind="reply", purpose=purpose, model=MODEL, messages=messages,
                           temperature=0.5, max_tokens=700)

        draft = call(q.messages, "mem0_refined_reply")
        text, steps = m.finalize(q, draft, lambda msgs: call(msgs, "mem0_refined_retry"))
        result = m.delivery.screen(q.plan, text, q.language)
        steps_seen.update(steps)
        replies[k] = dict(prompt=dataclasses.asdict(q), draft=draft, steps=steps, **dataclasses.asdict(result))
        save("replies.json", replies)
        save("blind.json", [dict(id=x, question=blind[x]["question"], criteria=blind[x]["criteria"],
                                 answer=replies[x]["text"]) for x in replies])
        print(k, ",".join(steps), "cost", round(prior + ledger.spent_inr, 3), flush=True)
    ledger.assert_no_unresolved()
    assert len(replies) == len(prepared)
    print("finished", dict(steps_seen), "total", round(prior + ledger.spent_inr, 3))
    if args.live:
        (out / "complete").write_text("ok")
        os.chmod(out / "complete", 0o600)


if __name__ == "__main__":
    main()
