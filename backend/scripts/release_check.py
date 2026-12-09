"""Pre-release quality and regression gate for Jothidar.

    cd backend && python -m scripts.release_check --baseline <eval json> [--yes]

Runs in order:
  1. pytest on the free gate replays (tests/test_companion_replays.py)
  2. eval_companion on jothidar_sheet.json and jothidar_chart_traps.json (live config, --runs 2)
  3. eval_replay_chats on every *.json in backend/evals/replays/chats/ (--runs 3)

Prints planned model calls and estimated cost first, and stops unless --yes is passed.
Exits 1 if any gate replay fails, any chat expect fails in >= 2 of 3 runs, or any of the
8 mark averages drops by more than 0.1 vs --baseline.
"""
import argparse
import asyncio
import json
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

from app.companion import store
from app.services import gemini_client
from scripts import eval_companion, eval_replay_chats

BACKEND_DIR = Path(__file__).resolve().parents[1]
GATE_TEST_PATH = "tests/test_companion_replays.py"
SHEET_SPEC = BACKEND_DIR / "scripts" / "evals" / "jothidar_sheet.json"
TRAPS_SPEC = BACKEND_DIR / "scripts" / "evals" / "jothidar_chart_traps.json"
CHATS_DIR = BACKEND_DIR / "evals" / "replays" / "chats"

MARKS = eval_companion.MARKS
DROP_THRESHOLD = 0.1   # marks are 0-1 averages: a 0.1 drop is 10 points (0.5 let a real drop pass, review 7 Dec)
EVAL_RUNS = 2
CHAT_RUNS = 3
CHAT_FAIL_MIN_RUNS = 2
DEFAULT_MODEL = "google/gemini-3.1-flash-lite"


def live_config_name(spec: dict) -> str:
    """Pick the live config key from an eval spec ('live' if present, else 'guard_on', else first)."""
    configs = spec.get("configs") or {}
    if "live" in configs:
        return "live"
    if "guard_on" in configs:
        return "guard_on"
    if configs:
        return next(iter(configs))
    raise ValueError("eval spec has no configs")


def _list_chat_files() -> list[Path]:
    return sorted(CHATS_DIR.glob("*.json")) if CHATS_DIR.exists() else []


def estimate_plan(
    sheet_path: Path = SHEET_SPEC,
    traps_path: Path = TRAPS_SPEC,
    chat_files: list[Path] | None = None,
) -> tuple[int, float, dict[str, int]]:
    """Estimate total model calls and USD cost using eval_companion._cost without making AI calls."""
    if chat_files is None:
        chat_files = _list_chat_files()

    synthetic_calls: list[tuple[str, str, int, int]] = []
    counts = {"sheet": 0, "traps": 0, "chats": 0, "chat_files": len(chat_files)}

    for key, spec_path in (("sheet", sheet_path), ("traps", traps_path)):
        if not spec_path.exists():
            continue
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        cfg_name = live_config_name(spec)
        model = (spec["configs"][cfg_name] or {}).get("model") or DEFAULT_MODEL
        questions = spec.get("questions") or []
        for q in questions:
            for _ in range(EVAL_RUNS):
                # Roughly 4 calls per companion eval turn (rewrite, kb judge, reply, chips/redo).
                for purpose in ("companion_kb_rewrite", "companion_kb_judge", "companion_reply", "companion_chips"):
                    synthetic_calls.append((purpose, model, 4000, 150))
                    counts[key] += 1
                if not q.get("format_only") and not q.get("small_talk"):
                    synthetic_calls.append(("eval_grader", eval_companion.GRADER_MODEL, 2500, 300))
                    counts[key] += 1

    for chat_path in chat_files:
        spec = json.loads(chat_path.read_text(encoding="utf-8"))
        planned_turns = len(spec.get("turns") or []) * CHAT_RUNS
        # Matches eval_replay_chats.py: roughly 2 calls per turn (rewrite + reply).
        for _ in range(planned_turns * 2):
            synthetic_calls.append(("companion_reply", DEFAULT_MODEL, 4000, 150))
            counts["chats"] += 1

    total_calls = counts["sheet"] + counts["traps"] + counts["chats"]
    est_cost = eval_companion._cost(synthetic_calls, eval_companion.PRICES)
    return total_calls, est_cost, counts


def load_eval_rows(path: Path) -> list[dict]:
    """Load rows from an eval_companion JSON output; prefer 'live' config when multiple configs exist."""
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = data["rows"] if isinstance(data, dict) and "rows" in data else data
    if not isinstance(rows, list):
        raise ValueError(f"{path} does not contain a list of eval rows")
    live_rows = [r for r in rows if r.get("config") == "live"]
    return live_rows if live_rows else rows


def average_marks(rows: list[dict]) -> dict[str, float]:
    """Average each of the 8 MARKS across rows that record it (supports 0-1 bools and numeric scales)."""
    avgs: dict[str, float] = {}
    for mark in MARKS:
        vals = [
            float(r["marks"][mark])
            for r in rows
            if isinstance(r.get("marks"), dict)
            and mark in r["marks"]
            and isinstance(r["marks"][mark], (bool, int, float))
        ]
        if vals:
            avgs[mark] = sum(vals) / len(vals)
    return avgs


def compare_marks(
    current_rows: list[dict],
    baseline_rows: list[dict],
    threshold: float = DROP_THRESHOLD,
) -> tuple[dict[str, dict], list[str]]:
    """Compare the 8 mark averages of current_rows against baseline_rows.

    Returns (per_mark_dict, failed_mark_names) where a mark fails if baseline - current > threshold x its range
    (0.1 on a 0-1 mark, 0.4 on a 1-5 mark).
    """
    cur_avgs = average_marks(current_rows)
    base_avgs = average_marks(baseline_rows)
    comparisons: dict[str, dict] = {}
    failed: list[str] = []

    for mark in MARKS:
        base_val = base_avgs.get(mark)
        cur_val = cur_avgs.get(mark)
        if base_val is not None and cur_val is not None:
            delta = cur_val - base_val
            drop = base_val - cur_val
            # threshold is a share of the mark's range: 0.1 on a 0-1 mark, 0.4 on a 1-5 mark
            span = 4.0 if max(base_val, cur_val) > 1.0 else 1.0
            is_fail = round(drop, 9) > threshold * span
        else:
            delta = None
            is_fail = False
        comparisons[mark] = {
            "baseline": base_val,
            "current": cur_val,
            "delta": delta,
            "failed": is_fail,
        }
        if is_fail:
            failed.append(mark)
    return comparisons, failed


def chat_expect_failures(rows: list[dict], min_failures: int = CHAT_FAIL_MIN_RUNS) -> list[dict]:
    """Return any (turn, expect_key) that failed in >= min_failures runs."""
    fail_counts: dict[tuple[int, str], int] = {}
    run_counts: dict[tuple[int, str], int] = {}
    for r in rows:
        turn = int(r.get("turn", 0))
        checks = r.get("checks") or {}
        for key, ok in checks.items():
            k = (turn, key)
            run_counts[k] = run_counts.get(k, 0) + 1
            if not ok:
                fail_counts[k] = fail_counts.get(k, 0) + 1
    failures = []
    for (turn, key), fails in sorted(fail_counts.items()):
        if fails >= min_failures:
            failures.append({
                "turn": turn,
                "expect": key,
                "failures": fails,
                "runs": run_counts[(turn, key)],
            })
    return failures


def _run_gate_replays() -> tuple[bool, str]:
    """Run pytest on the free gate replays and return (passed, summary_line)."""
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", GATE_TEST_PATH, "-q"],
        cwd=str(BACKEND_DIR),
        capture_output=True,
        text=True,
    )
    if proc.stdout:
        print(proc.stdout.rstrip())
    if proc.stderr:
        print(proc.stderr.rstrip(), file=sys.stderr)
    lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    summary = lines[-1] if lines else f"exit code {proc.returncode}"
    return proc.returncode == 0, summary


async def _run_companion_eval(spec_path: Path, config_name: str, runs: int) -> tuple[bool, list[dict], float]:
    """Run eval_companion in-process for one spec and config."""
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    companion = await store.get_companion(spec["tenant_id"], spec["companion_id"])
    if not companion:
        print(f"character not found for {spec_path.name}")
        return False, [], 0.0

    eval_companion._reply_format(spec)
    cfg = spec["configs"][config_name]
    questions = spec["questions"]
    today = date.today()
    real_record = gemini_client.record_tokens
    try:
        eval_companion._meter()
        sem = asyncio.Semaphore(4)
        jobs = [
            eval_companion._one(spec, companion, config_name, cfg, q, n, sem, today)
            for n in range(1, runs + 1)
            for q in questions
        ]
        rows = await asyncio.gather(*jobs)
    finally:
        gemini_client.record_tokens = real_record

    eval_companion.repeat_marks(rows, questions)
    out = Path(f"eval_{spec_path.stem}_{int(time.time())}.json")
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    eval_companion._table(rows, {config_name: cfg}, questions)
    print(f"\nEvery reply: {out}")

    total_cost = sum(r.get("cost", 0.0) + r.get("grader_cost", 0.0) for r in rows)
    return True, rows, total_cost


async def _run_chat_replay(chat_path: Path, runs: int) -> tuple[str, list[dict], float]:
    """Run eval_replay_chats in-process for one chat JSON file."""
    spec = json.loads(chat_path.read_text(encoding="utf-8"))
    rows = await eval_replay_chats._run_all(spec, runs)
    passed = sum(1 for r in rows if r["passed"])
    total = len(rows)
    total_cost = sum(r.get("cost", 0.0) for r in rows)
    print(f"Summary ({spec['id']}): {passed}/{total} turns passed | cost ${total_cost:.4f}")

    out_path = Path(f"eval_replay_{spec['id']}_{int(time.time())}.json")
    out_path.write_text(
        json.dumps(
            {"id": spec["id"], "runs": runs, "passed": passed, "total": total, "cost": total_cost, "rows": rows},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return spec["id"], rows, total_cost


def _summarize_traps(rows: list[dict]) -> str:
    traps = [r for r in rows if r.get("marks") and "facts" in r["marks"]]
    if not traps:
        return "0 trap answers"
    parts = [f"{m} {sum(bool(r['marks'].get(m)) for r in traps)}/{len(traps)}" for m in eval_companion.TRAP_MARKS]
    return ", ".join(parts)


def _summarize_sheet(rows: list[dict], failed_marks: list[str]) -> str:
    preds = [r for r in rows if isinstance(r.get("marks"), dict) and "names" in r["marks"]]
    if failed_marks:
        return f"drop > {DROP_THRESHOLD}: {', '.join(failed_marks)}"
    return f"{len(preds)} prediction answers"


def _print_report(
    part_rows: list[tuple[str, bool, str, float]],
    comparisons: dict[str, dict],
) -> None:
    print("\n== Release check ==")
    print(f"{'Part':<32} {'Status':<7} {'Detail':<42} {'Cost':>9}")
    total_cost = 0.0
    for name, ok, detail, cost in part_rows:
        total_cost += cost
        status = "PASS" if ok else "FAIL"
        print(f"{name:<32} {status:<7} {detail[:42]:<42} ${cost:>8.4f}")
    print(f"Total cost: ${total_cost:.4f}")

    print("\n== 8 marks vs baseline ==")
    print(f"{'Mark':<10} {'Baseline':>9} {'Current':>9} {'Delta':>9}  {'Status'}")
    for mark in MARKS:
        entry = comparisons[mark]
        b = f"{entry['baseline']:.2f}" if entry["baseline"] is not None else "n/a"
        c = f"{entry['current']:.2f}" if entry["current"] is not None else "n/a"
        d = f"{entry['delta']:+.2f}" if entry["delta"] is not None else "n/a"
        status = f"FAIL (drop > {DROP_THRESHOLD})" if entry["failed"] else "PASS"
        print(f"{mark:<10} {b:>9} {c:>9} {d:>9}  {status}")


async def _run_paid(chat_files: list[Path]) -> tuple[
    tuple[bool, list[dict], float],
    tuple[bool, list[dict], float],
    list[tuple[str, list[dict], float]],
]:
    sheet_spec = json.loads(SHEET_SPEC.read_text(encoding="utf-8"))
    traps_spec = json.loads(TRAPS_SPEC.read_text(encoding="utf-8"))
    sheet_res = await _run_companion_eval(SHEET_SPEC, live_config_name(sheet_spec), EVAL_RUNS)
    traps_res = await _run_companion_eval(TRAPS_SPEC, live_config_name(traps_spec), EVAL_RUNS)
    chat_results = [await _run_chat_replay(p, CHAT_RUNS) for p in chat_files]
    return sheet_res, traps_res, chat_results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Jothidar release checks and compare 8 marks against baseline.")
    parser.add_argument("--baseline", required=True, help="Path to baseline eval_companion JSON output")
    parser.add_argument("--yes", action="store_true", help="Confirm running real paid model calls")
    args = parser.parse_args(argv)

    chat_files = _list_chat_files()
    total_calls, est_cost, counts = estimate_plan(chat_files=chat_files)
    print(
        f"Planned model calls: ~{total_calls} "
        f"(sheet: ~{counts['sheet']}, traps: ~{counts['traps']}, "
        f"chats: ~{counts['chats']} across {counts['chat_files']} file(s)) | "
        f"estimated cost: ${est_cost:.4f}"
    )
    if not args.yes:
        print("Pass --yes to run.")
        return 1

    baseline_rows = load_eval_rows(Path(args.baseline))

    gate_ok, gate_summary = _run_gate_replays()
    if not gate_ok:   # the free check failed: no point paying for the rest (review 7 Dec 2026)
        print(f"gate_replays FAIL: {gate_summary}\nStopped before the paid steps.")
        return 1
    sheet_res, traps_res, chat_results = asyncio.run(_run_paid(chat_files))

    sheet_ok, sheet_rows, sheet_cost = sheet_res
    traps_ok, traps_rows, traps_cost = traps_res

    comparisons, failed_marks = compare_marks(sheet_rows, baseline_rows)
    sheet_passed = sheet_ok and not failed_marks

    part_rows: list[tuple[str, bool, str, float]] = [
        ("gate_replays", gate_ok, gate_summary, 0.0),
        ("eval_jothidar_sheet", sheet_passed, _summarize_sheet(sheet_rows, failed_marks), sheet_cost),
        ("eval_jothidar_chart_traps", traps_ok, _summarize_traps(traps_rows), traps_cost),
    ]

    chats_passed = True
    if not chat_results:
        part_rows.append(("replay_chats", True, "0 chat files", 0.0))
    for cid, rows, cost in chat_results:
        failures = chat_expect_failures(rows)
        ok = len(failures) == 0
        if not ok:
            chats_passed = False
        detail = (
            f"{sum(1 for r in rows if r['passed'])}/{len(rows)} turns passed"
            if ok
            else f"turn {failures[0]['turn']} {failures[0]['expect']} failed {failures[0]['failures']}/{failures[0]['runs']}"
        )
        part_rows.append((f"replay_chats:{cid}", ok, detail, cost))

    _print_report(part_rows, comparisons)

    overall_ok = gate_ok and sheet_passed and traps_ok and chats_passed
    return 0 if overall_ok else 1


if __name__ == "__main__":
    from app.services import token_meter
    token_meter.mark_process_as_testing()   # AI Spend: this run's spend is Testing, not the client's
    raise SystemExit(main())
