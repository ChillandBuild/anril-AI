"""The 15-minute bug scan (job bug-scan): server-log errors and failed test runs on main become bug_reports rows.

Each run reads the 15 minutes that ended 2 minutes before its own slot, so no cursor is kept: the 06:45 run reads
06:28 to 06:43, the 07:00 run 06:43 to 06:58. The 2 minutes let Render and GitHub finish writing.
- render_log: one bug per kind of error (services/backend_health.error_kind), counted once per line. Never closes
  itself: a quiet log only means nobody hit that path.
- ci_failure: one bug per failed job and set of failed tests. A later passing run of that job on main closes it.
No AI and no message to anyone: it only reads Render and GitHub and writes bug_reports.
"""
import logging
from datetime import datetime, timedelta, timezone

import httpx

from app.services import backend_health as bh
from app.services.bug_reports import VIEWS

logger = logging.getLogger(__name__)

WINDOW = timedelta(minutes=15)
SETTLE = timedelta(minutes=2)
LOG_PAGES = 10
RUNS_PER_SCAN = 20
MAX_KINDS = 50   # the most common kinds of one scan; a flood of different texts is not hundreds of rows
_RANK = {"info": 0, "warning": 1, "critical": 2}


def _file(db, source: str, title: str, fingerprint: str, detail: dict, severity: str, times: int = 1) -> str:
    """record_bug_report adds 1 per call (migration 399). The rest of the count and a rise in priority are added
    after it. Only this job writes these rows and it never runs twice at once, so the read-then-write is safe.
    Priority only goes up: a burst of 20 once is worth a look even if the error is quiet afterwards."""
    bug_id = db.rpc("record_bug_report", {
        "p_source": source, "p_title": title, "p_fingerprint": fingerprint, "p_detail": detail, "p_severity": severity,
    }).execute().data
    row = (db.table("bug_reports").select("occurrences, severity").eq("id", bug_id).limit(1).execute()).data
    if row:
        change = {}
        if times > 1:
            change["occurrences"] = row[0]["occurrences"] + times - 1
        if _RANK[severity] > _RANK.get(row[0]["severity"], 1):
            change["severity"] = severity
        if change:
            db.table("bug_reports").update(change).eq("id", bug_id).execute()
    return bug_id


def scan_logs(db, http: httpx.Client, start: datetime, end: datetime) -> int:
    logs, capped = bh.render_error_logs(http, start, end, LOG_PAGES)
    if capped:
        logger.warning("Bug scan: more than %s error lines between %s and %s; the rest are not counted",
                       LOG_PAGES * 100, bh.iso(start), bh.iso(end))
    kinds = sorted(bh.group_errors(logs), key=lambda k: k["count"], reverse=True)
    if len(kinds) > MAX_KINDS:
        logger.warning("Bug scan: %s kinds of error between %s and %s; only the %s most common are filed",
                       len(kinds), bh.iso(start), bh.iso(end), MAX_KINDS)
        kinds = kinds[:MAX_KINDS]
    for kind in kinds:
        _file(db, "render_log", kind["title"], kind["fingerprint"],
              {"module": kind["module"], "example": kind["example"]}, bh.severity(kind, kind["count"]), kind["count"])
    return len(kinds)


def _ci_bug(failed: dict, run: dict) -> tuple[str, str, dict]:
    job, tests, steps = failed["job"], failed["tests"], failed["steps"]
    if tests:
        title = f"{job}: {tests[0]}" + (f" and {len(tests) - 1} more" if len(tests) > 1 else "")
    else:
        title = f"{job}: {', '.join(steps) or 'failed'}"
    fingerprint = f"ci:{job}:{','.join(tests) or ','.join(steps)}"[:200]
    detail = {"job": job, "steps": steps, "tests": tests, "commit": run["head_sha"][:8], "run_url": run.get("html_url"),
              "run_started": _started(run)}
    return title[:200], fingerprint, detail


def _started(run: dict) -> str:
    return run.get("created_at") or run["updated_at"]


def scan_tests(db, http: httpx.Client, start: datetime, end: datetime) -> tuple[int, int]:
    runs = [r for r in bh.ci_runs(http, RUNS_PER_SCAN) if start <= bh.parse_time(r["updated_at"]) < end]
    filed = closed = 0
    for run in sorted(runs, key=lambda r: r["updated_at"]):   # oldest first: a fail then a pass ends closed
        jobs = bh.run_jobs(http, run)
        for job in jobs:
            if job.get("conclusion") == "failure":
                title, fingerprint, detail = _ci_bug(bh.failed_job(http, job), run)
                _file(db, "ci_failure", title, fingerprint, detail, "warning")
                filed += 1
        passed = {j["name"] for j in jobs if j.get("conclusion") == "success"}   # skipped is not passed
        if not passed:
            continue
        open_bugs = (db.table("bug_reports").select("id, detail").eq("source", "ci_failure")
                     .in_("status", VIEWS["open"]).execute()).data or []
        for bug in open_bugs:
            detail = bug.get("detail") or {}
            # Only a run started after the failing one: a slow pass of an older commit says nothing about a newer one.
            if detail.get("job") in passed and _started(run) >= detail.get("run_started", ""):
                note = {"commit": run["head_sha"][:8], "at": run["updated_at"]}
                db.table("bug_reports").update({"status": "merged", "detail": {**bug["detail"], "passed_again": note}}) \
                    .eq("id", bug["id"]).execute()
                closed += 1
    return filed, closed


def scan(slot: int, db=None, transport: httpx.BaseTransport | None = None) -> dict:
    """Both halves always run. A missing key skips its half quietly (Backend health says so); any other failure
    is raised after both halves, so the job shows failed on Schedulers."""
    if db is None:
        from app.db.supabase import get_supabase
        db = get_supabase()
    end = datetime.fromtimestamp(slot, timezone.utc) - SETTLE
    start = end - WINDOW
    out = {"log_kinds": 0, "ci_filed": 0, "ci_closed": 0}
    errors: list[Exception] = []
    with bh.client(transport) as http:
        try:
            out["log_kinds"] = scan_logs(db, http, start, end)
        except bh.KeyMissing:
            pass
        except Exception as e:
            errors.append(e)
        try:
            out["ci_filed"], out["ci_closed"] = scan_tests(db, http, start, end)
        except bh.KeyMissing:
            pass
        except Exception as e:
            errors.append(e)
    if out != {"log_kinds": 0, "ci_filed": 0, "ci_closed": 0}:
        logger.info("Bug scan %s to %s: %s", bh.iso(start), bh.iso(end), out)
    if errors:
        raise errors[0]
    return out
