"""Runs the sealed exam, one case at a time. Free unless --paid.

python -m evals.companion_memory.long_exam.run --exam <folder> --out <new folder>
A finished case is kept and not run again. A case cut off half way needs a person to look at the ledger.
"""
import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

from . import sealed

# USD per million tokens as (in, out), and the bytes one token covered in the 19 Dec paid runs, rounded down.
RATES = {"writer": (0.05, 0.25, 4.5), "reply": (0.036, 0.35, 3.5), "embed": (0.20, 0, 2.5)}
OUT_TOKENS = {"writer": 418, "reply": 250, "embed": 0}
# What the seven Mem0 writer calls in that ledger really paid per million input tokens. It fits a discount for
# repeating the same long instructions, but the ledger did not record cached tokens, so it is not promised.
WRITER_REPEATED = 0.0056


def size(call):
    return len(json.dumps(call["request"], ensure_ascii=False).encode())


def estimate(results, inr=100):
    """Cost of the same calls when paid, from the real request sizes of a free run: likely, and without the discount."""
    roles = {}
    for role, (rate_in, rate_out, per_token) in RATES.items():
        calls = [c for r in results for c in r["calls"] if c["role"] == role]
        tokens = sum(size(c) for c in calls) / per_token
        out = len(calls) * OUT_TOKENS[role] * rate_out
        likely = WRITER_REPEATED if role == "writer" else rate_in
        roles[role] = {"calls": len(calls), "input_tokens": round(tokens),
                       "inr": round((tokens * likely + out) / 1e6 * inr, 3),
                       "inr_no_discount": round((tokens * rate_in + out) / 1e6 * inr, 3)}
    return {"roles": roles} | {k: round(sum(r[k] for r in roles.values()), 2) for k in ("inr", "inr_no_discount")}


def plumbing(results):
    """What must be true whatever the models say."""
    probes = [(r["id"], p) for r in results for p in r["probes"]]
    return {
        "cases": len(results), "turns": sum(len(r["turns"]) for r in results), "questions": len(probes),
        "leaks": [(c, p["id"]) for c, p in probes if p["leaks"]],
        "memory_missing_from_prompt": [(c, p["id"]) for c, p in probes if p["context"] and not p["context_in_prompt"]],
        "lookup_errors": [(c, p["id"]) for c, p in probes if p["lookup_error"]],
        "lookups_over_the_apps_limit": [(c, p["id"]) for c, p in probes if p["lookup_too_slow"]],
        "nothing_matched_the_forget_request": [r["id"] for r in results for a in r["actions"] if a.get("picked") == []],
        "failed_replies": [(c, p["id"]) for c, p in probes if p["reply_failed"]],
        "parked": [(r["id"], t["id"]) for r in results for t in r["turns"] if t["result"] == "parked"],
    }


def fingerprint(exam, args, mode):
    """What this folder's results were made with. A resumed run must match all of it."""
    from app.companion.memory_v3.live_providers import EMBED_MODEL

    backend = Path(__file__).parents[3]
    code = hashlib.sha256()
    for path in sorted([*backend.glob("app/**/*.py"), *Path(__file__).parent.glob("*.py"), Path(__file__).parents[1] / "staging_meter.py"]):
        code.update(path.read_bytes())
    if mode == "paid":
        from .setups import SETUPS
        routes = SETUPS[args.setup]
        writer = (routes["writer"].model if "writer" in routes
                  else json.loads((args.replay / "run.json").read_text())["writer"])
        models = {"writer": writer, "reply": routes["reply"].model, "embed": "google/" + EMBED_MODEL, "setup": args.setup,
                  "ledger": str(args.ledger.resolve()), "replay": str(args.replay.resolve()) if args.replay else None}
    else:
        models = dict.fromkeys(("writer", "reply", "embed"), "free stand-in")
    return {"mode": mode, "exam": sealed.digest(exam / "SEAL.sha256"), "code": code.hexdigest(), "engine": "mem0_oss", **models,
            "cap_inr": args.cap_inr if mode == "paid" else None,
            "unknown_allowed": args.unknown_allowed if mode == "paid" else 0}


def main(argv=None):
    args = argparse.ArgumentParser()
    args.add_argument("--exam", type=Path, required=True)
    args.add_argument("--out", type=Path, required=True)
    args.add_argument("--only", nargs="*")
    args.add_argument("--paid", action="store_true")
    args.add_argument("--cap-inr", type=float)
    args.add_argument("--unknown-allowed", type=int, default=0)
    args.add_argument("--setup", choices=("luna", "haiku", "sonnet"), default="luna")
    args.add_argument("--ledger", type=Path, help="one file for every run under the same approval")
    args.add_argument("--replay", type=Path, help="finished run whose memories the replies are given")
    args = args.parse_args(argv)
    args.ledger = args.ledger or args.out / "ledger.sqlite"
    cases = [c for c in sealed.load(args.exam) if not args.only or c["id"] in args.only]
    args.out.mkdir(parents=True, exist_ok=True, mode=0o700)

    from .runner import Stop, run_case

    mode = "paid" if args.paid else "offline"
    if args.paid and (not args.cap_inr or args.cap_inr <= 0):
        raise SystemExit("A paid run needs --cap-inr, the amount that was approved")
    if (args.setup == "sonnet") != bool(args.replay):
        raise SystemExit("Sonnet, and only Sonnet, needs --replay with a finished run")
    made_with, note = fingerprint(args.exam, args, mode), args.out / "run.json"
    if note.exists():
        changed = [k for k, v in json.loads(note.read_text()).items() if made_with.get(k) != v]
        if changed:
            raise SystemExit(f"This folder was made with another {', '.join(changed)}. Use a new folder")
    elif any(args.out.iterdir()):
        raise SystemExit("This folder is not empty and does not say how it was made. Use a new folder")
    else:
        note.write_text(json.dumps(made_with, indent=1))

    if args.paid:
        from .paid import ExamMeter
        api = ExamMeter(args.ledger, os.environ["OPENROUTER_API_KEY"],
                        setup=args.setup, claude_key=os.environ.get("ANTHROPIC_API_KEY"),
                        cap=int(args.cap_inr / 100 * 10**9), unknown_allowed=args.unknown_allowed,
                        limits={"writer": 420, "reply": 260, "embed": 1700})
    else:
        from .offline import Offline
        api = Offline()
    confirm = getattr(api, "confirm", lambda: None)
    confirm()
    results = []
    for case in cases:
        done, work = args.out / f"{case['id']}.json", args.out / "work" / case["id"]
        if done.exists():
            result = json.loads(done.read_text())
        else:
            if work.exists():
                raise SystemExit(f"{case['id']} was cut off half way: check the ledger before running it again")
            asked = api
            if args.replay:
                from .paid import Replay
                asked = Replay(api, json.loads((args.replay / done.name).read_text()),
                               json.loads((args.replay / "work" / case["id"] / "vectors.json").read_text()))
            try:
                result = dict(run_case(case, asked, work), mode=mode)
            except Stop as stop:
                confirm()
                raise SystemExit(f"Stopped in {case['id']}: {stop}")
            (work / "result.json").write_text(json.dumps(result, ensure_ascii=False))   # kept if a receipt is wrong
            confirm()
            done.write_text(json.dumps(result, ensure_ascii=False, indent=1))
            print(case["id"], "done", flush=True)
        results.append(result)
    summary = {"mode": mode, "plumbing": plumbing(results), "estimate": estimate(results)}
    (args.out / "summary.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    from app.services import token_meter

    token_meter.mark_process_as_testing()
    sys.exit(main())
