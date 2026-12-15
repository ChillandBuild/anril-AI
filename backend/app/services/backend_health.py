"""Developer console > Backend health, and the readers the 15-minute bug scan uses (services/bug_scan.py).

Reads Render (deploys, restarts, error lines in the server log) and GitHub (test runs on main) with two read-only
keys that Prem added in Render: HEALTH_RENDER_API_KEY and HEALTH_GITHUB_TOKEN. Only GET requests, never a change.
Log lines can name customers, so every text is grouped and passed through hide_people before it is shown or saved.
"""
import logging
import re
import time
from datetime import datetime, timedelta, timezone

import httpx

from app.config import settings
from app.services.hide_people import hide_people

logger = logging.getLogger(__name__)

RENDER_API = "https://api.render.com/v1"
GITHUB_API = "https://api.github.com"
DEFAULT_REPO = "ChillandBuild/anril-AI"
CACHE_SECONDS = 60
LOG_PAGES = 10          # 100 lines a page: the page reads at most 1,000 error lines
HIGH_IN_ONE_SCAN = 20   # this many of one kind in 15 minutes is High


class KeyMissing(Exception):
    pass


class KeyRefused(Exception):
    pass


class Unreachable(Exception):
    pass


# --- times ---------------------------------------------------------------------------------------------------------

def parse_time(value: str) -> datetime:
    """Render writes nanoseconds ("06:24:22.626350648Z"); Python reads up to microseconds."""
    value = re.sub(r"(\.\d{6})\d+", r"\1", value.replace("Z", "+00:00"))
    return datetime.fromisoformat(value)


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- one error line ------------------------------------------------------------------------------------------------

# "2026-12-14 06:24:22,368 [ERROR] app.services.ai_reply: LLM reply failed ...". A traceback's last line
# ("httpx.HTTPStatusError: ...") has no module name: it repeats the line above, so it is not counted.
_LINE = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d+ \[ERROR\] ([\w.]+): (.+)$", re.S)
_URL = re.compile(r"https?://[^\s'\"]+")
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f-]{27}", re.I)
# Trace ids, keys and file names: 20+ characters with a capital, digit or dash, different every time. A code name
# like send_template_message is all small letters, so it stays and two functions stay two kinds.
_TOKEN = re.compile(r"(?<![\w-])(?=[\w-]*[A-Z0-9-])[\w-]{20,}(?![\w-])")
_LONG_NUMBER = re.compile(r"\d{4,}")           # ids and phone numbers; a status code like 402 stays
# A failed job's own line: that failure is already a bug (bug_reports.job_failure), so it is not counted twice.
_JOB_ENDED = re.compile(r"^Job \S+ ended with status: Error")


def parse_error_line(message: str) -> tuple[str, str] | None:
    found = _LINE.match(message.strip())
    if not found or (found.group(1) == "procrastinate.worker" and _JOB_ENDED.match(found.group(2))):
        return None
    return found.group(1), found.group(2).strip()


def _without_secrets(text: str) -> str:
    """A URL loses its ?query and any user:password@ (keys travel there), a long token becomes "…" and a number of
    4+ digits "#" (OTPs, pins, phone numbers)."""
    text = _URL.sub(lambda m: re.sub(r"//[^/@\s]*@", "//", m.group(0).split("?")[0]), text)
    return _LONG_NUMBER.sub("#", _TOKEN.sub("…", text))


def _shape(text: str) -> str:
    """The same error with different ids, leads or numbers gives the same text."""
    text = _without_secrets(_UUID.sub("#", text)).replace("…", "#")   # ids first: hiding numbers would cut them up
    return " ".join(text.split())


def error_kind(module: str, text: str) -> dict:
    shape = hide_people(_shape(text), 400) or "No error text"
    return {
        "module": module,
        "title": f"{module.rsplit('.', 1)[-1]}: {shape}"[:200],
        "fingerprint": f"log:{module}:{shape}"[:200],
        "example": hide_people(f"{module}: {_without_secrets(text)}", 500),
        "transient": '"is_transient":true' in text.replace(" ", ""),
    }


def severity(kind: dict, times: int) -> str:
    """bug_reports.severity: Meta's own "try again" errors are Low, many in one scan High, the rest Normal."""
    if kind["transient"]:
        return "info"
    return "critical" if times >= HIGH_IN_ONE_SCAN else "warning"


def group_errors(logs: list[dict]) -> list[dict]:
    """One entry per kind. peak = the most in any one of the scan's 15-minute windows (:43 to :58 and so on, see
    bug_scan), so the page calls High exactly what the scan would."""
    kinds: dict[str, dict] = {}
    quarters: dict[str, dict[int, int]] = {}
    for log in logs:
        parsed = parse_error_line(log.get("message") or "")
        if not parsed:
            continue
        kind, moment = error_kind(*parsed), parse_time(log["timestamp"])
        at = iso(moment)
        group = kinds.setdefault(kind["fingerprint"], {**kind, "count": 0, "first": at, "last": at})
        group["count"] += 1
        group["first"], group["last"] = min(group["first"], at), max(group["last"], at)
        per = quarters.setdefault(kind["fingerprint"], {})
        quarter = (int(moment.timestamp()) + 120) // 900   # :43 to :58, as bug_scan reads them
        per[quarter] = per.get(quarter, 0) + 1
        group["peak"] = max(per.values())
    return list(kinds.values())


_FAILED_TEST = re.compile(r"FAILED tests/(\S+)")


def failed_tests(log: str) -> list[str]:
    return sorted(set(_FAILED_TEST.findall(log)))


# --- Render and GitHub, read only ----------------------------------------------------------------------------------

def client(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    # GitHub sends job logs through a redirect to its file store; httpx drops the token on that other host.
    return httpx.Client(timeout=10, follow_redirects=True, transport=transport)


def _get(http: httpx.Client, url: str, params: dict | None, token: str, who: str, needs: str):
    try:
        response = http.get(url, params=params, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    except httpx.HTTPError as e:
        raise Unreachable(f"{who} did not answer.") from e
    if response.status_code in (401, 403):
        raise KeyRefused(f"{who} refused the key ({response.status_code}). {needs}")
    if response.status_code >= 400:
        raise Unreachable(f"{who} answered {response.status_code}.")
    return response


def render(http: httpx.Client, path: str, params: dict | None = None):
    key = settings.health_render_api_key
    if not key:
        raise KeyMissing("Add HEALTH_RENDER_API_KEY in Render > anril-AI > Environment.")
    if not settings.render_service_id:
        raise KeyMissing("RENDER_SERVICE_ID is not set: Render sets it only on its own servers.")
    return _get(http, f"{RENDER_API}{path}", params, key, "Render",
                "It needs Read on Services, Deploys and Monitoring.").json()


def github(http: httpx.Client, path: str, params: dict | None = None, text: bool = False):
    token = settings.health_github_token
    if not token:
        raise KeyMissing("Add HEALTH_GITHUB_TOKEN in Render > anril-AI > Environment.")
    repo = settings.render_git_repo_slug or DEFAULT_REPO
    response = _get(http, f"{GITHUB_API}/repos/{repo}{path}", params, token, "GitHub",
                    "It needs Actions: Read-only on anril-AI.")
    return response.text if text else response.json()


_owner_id: dict[str, str] = {}


def render_error_logs(http: httpx.Client, start: datetime, end: datetime, pages: int,
                      newest_first: bool = False) -> tuple[list[dict], bool]:
    """Error lines between start and end. True when there were more than the pages allow. Render keeps only the
    lines with "[ERROR]" (checked on the live log, 15 Dec 2026), so traceback tails do not use up the pages."""
    service = settings.render_service_id
    if service not in _owner_id:
        _owner_id[service] = render(http, f"/services/{service}")["ownerId"]
    params = {"ownerId": _owner_id[service], "resource": service, "level": "error", "text": "*[ERROR]*",
              "direction": "backward" if newest_first else "forward",
              "limit": 100, "startTime": iso(start), "endTime": iso(end)}
    logs: list[dict] = []
    for _ in range(pages):
        data = render(http, "/logs", params)
        logs += data.get("logs") or []
        if not data.get("hasMore"):
            return logs, False
        params = {**params, "startTime": data["nextStartTime"], "endTime": data["nextEndTime"]}
    return logs, True


def ci_runs(http: httpx.Client, count: int) -> list[dict]:
    """The latest finished test runs on main, newest first."""
    return github(http, "/actions/workflows/ci.yml/runs",
                  {"branch": "main", "event": "push", "status": "completed", "per_page": count}).get("workflow_runs") or []


def run_jobs(http: httpx.Client, run: dict) -> list[dict]:
    return github(http, f"/actions/runs/{run['id']}/jobs").get("jobs") or []


def failed_job(http: httpx.Client, job: dict) -> dict:
    steps = [s["name"] for s in job.get("steps") or [] if s.get("conclusion") == "failure"]
    tests: list[str] = []
    if any("pytest" in s for s in steps):
        try:
            log = github(http, f"/actions/jobs/{job['id']}/logs", text=True)
            tests = [hide_people(t, 200) for t in failed_tests(log)[:10]]   # a test id can carry made-up people
        except (KeyRefused, Unreachable):
            pass  # the job and step still say enough
    return {"job": job["name"], "steps": steps, "tests": tests}


# --- the page ------------------------------------------------------------------------------------------------------

_DEPLOY_STATUS = {"live": "live", "deactivated": "replaced", "canceled": "cancelled"}


def _deploy_status(status: str) -> str:
    if status in _DEPLOY_STATUS:
        return _DEPLOY_STATUS[status]
    return "failed" if status.endswith("failed") else "in progress"


def _reason(details: dict | None) -> str:
    reason = (details or {}).get("reason") or {}
    if reason.get("unhealthy"):
        return str(reason["unhealthy"])[:120]
    if reason.get("oomKilled"):
        return "ran out of memory"
    if reason.get("nonZeroExit"):
        code = reason["nonZeroExit"].get("exitCode", "?") if isinstance(reason["nonZeroExit"], dict) else "?"
        return f"crashed (exit code {code})"
    if reason.get("evicted"):
        return "moved to another machine by Render"
    return "stopped"


def _server(http: httpx.Client, now: datetime) -> dict:
    service = settings.render_service_id
    week, day = now - timedelta(days=7), now - timedelta(hours=24)
    deploys = [d.get("deploy", d) for d in render(http, f"/services/{service}/deploys", {"limit": 100})]
    events, capped = _events(http, service, week, now)
    live = next((d for d in deploys if d.get("status") == "live"), None)

    restarts, timeline = [], []
    for i, event in enumerate(events):
        if event.get("type") != "server_failed":
            continue
        at = parse_time(event["timestamp"])
        later = events[i + 1:]
        next_fail = next((e for e in later if e.get("type") == "server_failed"), None)
        back = next((e for e in later if e.get("type") == "server_available"
                     and (next_fail is None or e["timestamp"] < next_fail["timestamp"])), None)
        reason = _reason(event.get("details"))
        if at >= day:
            restarts.append({"at": iso(at), "reason": reason, "back_at": iso(parse_time(back["timestamp"])) if back else None})
        if at >= week:
            timeline.append({"kind": "restart", "at": iso(at), "text": reason, "status": "back" if back else "down"})
    for d in deploys:
        created = parse_time(d["createdAt"])
        if created < week:
            continue
        finished = parse_time(d["finishedAt"]) if d.get("finishedAt") else None
        commit = d.get("commit") or {}
        timeline.append({
            "kind": "deploy", "at": iso(created), "status": _deploy_status(d.get("status", "")),
            "text": (commit.get("message") or "").split("\n")[0][:100], "commit": (commit.get("id") or "")[:8],
            "seconds": int((finished - created).total_seconds()) if finished else None,
        })
    timeline.sort(key=lambda t: t["at"], reverse=True)
    return {
        "live": _live(live),
        "restarts": sorted(restarts, key=lambda r: r["at"], reverse=True),
        "timeline": timeline[:30],
        "capped": capped or len(deploys) == 100,
    }


EVENT_PAGES = 5


def _live(deploy: dict | None) -> dict | None:
    """A deploy from a settings change has no new commit, and one still starting has no finish time."""
    if not deploy:
        return None
    commit = deploy.get("commit") or {}
    return {"commit": (commit.get("id") or "")[:8], "message": (commit.get("message") or "").split("\n")[0][:100],
            "since": iso(parse_time(deploy.get("finishedAt") or deploy["createdAt"]))}


def _events(http: httpx.Client, service: str, start: datetime, end: datetime) -> tuple[list[dict], bool]:
    """A week of a service's events, oldest first. A deploy writes about six, so this pages: up to 500."""
    params = {"limit": 100, "startTime": iso(start), "endTime": iso(end)}
    events: list[dict] = []
    for _ in range(EVENT_PAGES):
        page = render(http, f"/services/{service}/events", params)
        events += [e.get("event", e) for e in page]
        if len(page) < 100 or not page[-1].get("cursor"):
            return sorted(events, key=lambda e: e["timestamp"]), False
        params = {**params, "cursor": page[-1]["cursor"]}
    return sorted(events, key=lambda e: e["timestamp"]), True


def _tests(http: httpx.Client) -> dict:
    runs = ci_runs(http, 1)
    if not runs:
        return {"run": None}
    run = runs[0]
    failed = [failed_job(http, j) for j in run_jobs(http, run) if j.get("conclusion") == "failure"] \
        if run.get("conclusion") == "failure" else []
    return {"run": {"sha": run["head_sha"][:8], "title": (run.get("display_title") or "")[:120],
                    "conclusion": run.get("conclusion"), "at": run.get("updated_at"), "url": run.get("html_url"),
                    "failed": failed}}


def _errors(http: httpx.Client, now: datetime) -> dict:
    logs, capped = render_error_logs(http, now - timedelta(hours=24), now, LOG_PAGES, newest_first=True)
    kinds = sorted(group_errors(logs), key=lambda k: (k["count"], k["last"]), reverse=True)
    return {
        "kinds": [{"id": k["fingerprint"], "title": k["title"], "count": k["count"], "first": k["first"], "last": k["last"],
                   "severity": severity(k, k["peak"]), "example": k["example"]} for k in kinds[:30]],
        "lines": sum(k["count"] for k in kinds), "total_kinds": len(kinds),
        "high": sum(severity(k, k["peak"]) == "critical" for k in kinds), "capped": capped,
    }


def _part(read) -> dict:
    try:
        return {"problem": None, **read()}
    except (KeyMissing, KeyRefused, Unreachable) as e:
        return {"problem": str(e)}
    except Exception:
        logger.exception("Backend health: a part could not be read")
        return {"problem": "Could not read this part. The server log has the error."}


_cache: dict[str, tuple[float, dict]] = {}


def forget_cache() -> None:
    _cache.clear()
    _owner_id.clear()


def overview(now: datetime | None = None, transport: httpx.BaseTransport | None = None) -> dict:
    """Read live when the page opens, kept for a minute so reloading does not use up Render's or GitHub's limits."""
    hit = _cache.get("page")
    if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1]
    now = now or datetime.now(timezone.utc)
    with client(transport) as http:
        out = {"checked_at": iso(now), "server": _part(lambda: _server(http, now)),
               "tests": _part(lambda: _tests(http)), "errors": _part(lambda: _errors(http, now))}
    _cache["page"] = (time.monotonic(), out)
    return out
