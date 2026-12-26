"""Dual-venv orchestrator for the 5-way memory benchmark.

Why two Python envs?
- `backend/.venv`      runs `card_v1`, `memory_v3` (+ `real.py` judge)
- `backend/.venv-mem0` runs `mem0_oss` (`mem0ai==2.2.1` + Qdrant, kept out of `backend/requirements.txt`)

Both subprocesses share the EXACT SAME `--ledger` JSON file so the combined hard INR cap
applies across all 5 engines. Outputs are merged into ONE sanitized report directory:
- `five-way-summary.json`
- `five-way-cases.csv`
- `five-way-report.md`

Default mode is `dry` (₹0). `--mode live` refuses unless BOTH `--approve-spend` and `--max-inr > 0` are passed.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys
from typing import Any

from evals.companion_memory import five_way_runner as fwr

APP_ENGINES = "card_v1,memory_v3"
MEM0_ENGINES = "mem0_oss"
DEFAULT_APP_PYTHON = pathlib.Path("/Users/prem/Documents/anril AI/backend/.venv/bin/python")
DEFAULT_MEM0_PYTHON = pathlib.Path(__file__).resolve().parents[2] / ".venv-mem0" / "bin" / "python"


def merge_five_way_parts(
    part_app: dict[str, Any],
    part_mem0: dict[str, Any],
    out_dir: pathlib.Path,
) -> dict[str, Any]:
    """Combine app-venv and mem0-venv JSON reports into ONE unified sanitized 5-way report."""
    engines: dict[str, Any] = {}
    engines.update(part_app.get("engines") or {})
    engines.update(part_mem0.get("engines") or {})
    ordered_engines = {e: engines[e] for e in fwr.ENGINES if e in engines}

    all_results = list(part_app.get("results") or []) + list(part_mem0.get("results") or [])
    cap = max(float(part_app.get("cap_inr") or 0.0), float(part_mem0.get("cap_inr") or 0.0))
    # Final ledger total from mem0 part (runs second against the same shared ledger file)
    spent = max(float(part_app.get("spent_inr") or 0.0), float(part_mem0.get("spent_inr") or 0.0))
    merged = {
        "mode": part_app.get("mode") or part_mem0.get("mode") or "mock",
        "quote": fwr.estimate_five_way_cost([]) if not part_app.get("quote") else {
            **part_app["quote"],
            "engines": {
                **(part_app["quote"].get("engines") or {}),
                **((part_mem0.get("quote") or {}).get("engines") or {}),
            },
        },
        "cap_inr": cap,
        "spent_inr": round(spent, 6),
        "cache_hits": int(part_app.get("cache_hits") or 0) + int(part_mem0.get("cache_hits") or 0),
        "blocked_calls": int(part_app.get("blocked_calls") or 0) + int(part_mem0.get("blocked_calls") or 0),
        "engines": ordered_engines,
        "results": all_results,
    }
    if part_app.get("quote") and part_mem0.get("quote"):
        for key in ("total_calls", "total_inr", "suggested_cap_inr"):
            merged["quote"][key] = round(sum(p["quote"][key] for p in (part_app, part_mem0)), 2)
    fwr._write_sanitized_reports(merged, out_dir)
    return merged


def run_dual_venv(
    *,
    mode: str,
    stories: str,
    out_dir: pathlib.Path,
    ledger_path: pathlib.Path,
    app_python: pathlib.Path = DEFAULT_APP_PYTHON,
    mem0_python: pathlib.Path = DEFAULT_MEM0_PYTHON,
    stories_dir: pathlib.Path | None = None,
    private_root: pathlib.Path = fwr.DEFAULT_PRIVATE_ROOT,
    max_inr: float = 0.0,
    approve_spend: bool = False,
    memory_ledger: pathlib.Path | None = None,
    review_dir: pathlib.Path | None = None,
    allow_safety_state: bool = False,
) -> dict[str, Any]:
    if memory_ledger and not review_dir:
        raise ValueError("A memory replay requires --review-dir")
    if mode == "live" and (not approve_spend or max_inr <= 0):
        raise PermissionError(
            "REFUSED: --mode live requires BOTH --approve-spend AND --max-inr > 0. "
            "No paid API calls were made."
        )
    if mode == "dry":
        # Dry quote runs cleanly in a single process with zero subprocesses.
        story_ids = None if stories.strip().lower() == "all" else {s.strip() for s in stories.split(",") if s.strip()}
        loaded = fwr.load_stories(stories_dir=stories_dir, private_root=private_root, story_ids=story_ids)
        return fwr.run_five_way(stories=loaded, mode="dry", engines=fwr.ENGINES,
                                memory_ledger=memory_ledger, review_queue=[] if review_dir else None)

    if not app_python.exists():
        raise FileNotFoundError(f"App venv python not found: {app_python}")
    if not mem0_python.exists():
        raise FileNotFoundError(f"Mem0 venv python not found: {mem0_python}")

    backend_dir = pathlib.Path(__file__).resolve().parents[2]
    part_app_dir = out_dir / "part-app"
    part_mem0_dir = out_dir / "part-mem0"
    common_args = [
        "-m", "evals.companion_memory.five_way_runner",
        "--mode", mode,
        "--stories", stories,
        "--private-root", str(private_root),
        "--ledger", str(ledger_path),
    ]
    if stories_dir is not None:
        common_args += ["--stories-dir", str(stories_dir)]
    if max_inr > 0:
        common_args += ["--max-inr", str(max_inr)]
    if approve_spend:
        common_args += ["--approve-spend"]
    if allow_safety_state:
        common_args.append("--allow-safety-state")
    if memory_ledger:
        common_args += ["--memory-ledger", str(memory_ledger.resolve())]
    app_review, mem0_review = [], []
    if review_dir:
        review_dir = review_dir.resolve()
        review_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
        app_review = ["--private-review", str(review_dir / "app.json")]
        mem0_review = ["--private-review", str(review_dir / "mem0.json")]

    env_app = dict(os.environ)
    # Force dummy DB credentials so the eval runner can never touch production Supabase.
    env_app["SUPABASE_URL"] = "http://localhost:54321"
    env_app["SUPABASE_SERVICE_KEY"] = "dummy"

    env_mem0 = dict(os.environ)
    env_mem0["MEM0_TELEMETRY"] = "false"

    subprocess.run(
        [str(app_python), *common_args, *app_review, "--engines", APP_ENGINES, "--out-dir", str(part_app_dir)],
        cwd=str(backend_dir),
        env=env_app,
        check=True,
    )
    subprocess.run(
        [str(mem0_python), *common_args, *mem0_review, "--no-real-mod", "--engines", MEM0_ENGINES, "--out-dir", str(part_mem0_dir)],
        cwd=str(backend_dir),
        env=env_mem0,
        check=True,
    )

    part_app = json.loads((part_app_dir / "five-way-summary.json").read_text(encoding="utf-8"))
    part_mem0 = json.loads((part_mem0_dir / "five-way-summary.json").read_text(encoding="utf-8"))
    return merge_five_way_parts(part_app, part_mem0, out_dir)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run all 5 memory engines across both venvs sharing one INR ledger.")
    ap.add_argument("--mode", choices=("dry", "mock", "live"), default="dry")
    ap.add_argument("--stories", default=",".join(fwr.DEFAULT_SMOKE_STORIES))
    ap.add_argument("--stories-dir", type=pathlib.Path, default=None)
    ap.add_argument("--private-root", type=pathlib.Path, default=fwr.DEFAULT_PRIVATE_ROOT)
    ap.add_argument("--out-dir", type=pathlib.Path, default=pathlib.Path("/tmp/anril-five-way-out"))
    ap.add_argument("--ledger", type=pathlib.Path, default=pathlib.Path("/tmp/anril-five-way-ledger.json"))
    ap.add_argument("--app-python", type=pathlib.Path, default=DEFAULT_APP_PYTHON)
    ap.add_argument("--mem0-python", type=pathlib.Path, default=DEFAULT_MEM0_PYTHON)
    ap.add_argument("--max-inr", type=float, default=0.0)
    ap.add_argument("--approve-spend", action="store_true")
    ap.add_argument("--memory-ledger", type=pathlib.Path)
    ap.add_argument("--review-dir", type=pathlib.Path, help="New private directory for independent grading, no judge calls")
    ap.add_argument("--allow-safety-state", action="store_true")
    args = ap.parse_args(argv)

    res = run_dual_venv(
        mode=args.mode,
        stories=args.stories,
        stories_dir=args.stories_dir,
        private_root=args.private_root,
        out_dir=args.out_dir,
        ledger_path=args.ledger,
        app_python=args.app_python,
        mem0_python=args.mem0_python,
        max_inr=args.max_inr,
        approve_spend=args.approve_spend,
        memory_ledger=args.memory_ledger,
        review_dir=args.review_dir,
        allow_safety_state=args.allow_safety_state,
    )
    print(json.dumps({"mode": res["mode"], "spent_inr": res.get("spent_inr"), "engines": res.get("engines"), "quote": res.get("quote")}, indent=2))
    return 0


if __name__ == "__main__":
    from app.services import token_meter
    token_meter.mark_process_as_testing()   # AI Spend: this run's spend is Testing, not the client's
    raise SystemExit(main())
