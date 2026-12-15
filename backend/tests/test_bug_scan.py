"""The 15-minute bug scan: server-log errors and failed test runs become bug_reports rows, one per kind."""
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import backend_health as bh
from app.services import bug_scan

from tests.test_backend_health import GEMINI, JOBS_FAILED, LEAD_A, LEAD_B, META, RUN_FAILED, RUN_OK, SERVICE, TAIL, _log

SLOT = int(datetime(2026, 12, 14, 6, 45, tzinfo=timezone.utc).timestamp())   # the 06:45 UTC run
IN_WINDOW, BEFORE = "2026-12-14T06:40:00Z", "2026-12-14T06:20:00Z"          # window: 06:28 to 06:43


class _Q:
    def __init__(self, db, name):
        self.db, self.rows, self.patch = db, db.tables[name], None

    def select(self, *_a, **_k): return self
    def limit(self, *_a): return self
    def eq(self, col, value): self.rows = [r for r in self.rows if r.get(col) == value]; return self
    def in_(self, col, values): self.rows = [r for r in self.rows if r.get(col) in values]; return self
    def update(self, patch): self.patch = patch; return self

    def execute(self):
        if self.patch is not None:
            for r in self.rows:
                r.update(self.patch)
        return MagicMock(data=[dict(r) for r in self.rows])


class _DB:
    """record_bug_report as migration 399 writes it: one open row per fingerprint, counted again on a repeat."""

    def __init__(self, rows=()):
        self.tables = {"bug_reports": [dict(r) for r in rows]}
        self.rpcs = []

    def table(self, name): return _Q(self, name)

    def rpc(self, name, args):
        assert name == "record_bug_report"
        self.rpcs.append(args)
        rows = self.tables["bug_reports"]
        same = next((r for r in rows if r["fingerprint"] == args["p_fingerprint"] and r["status"] != "merged"), None)
        if same:
            same["occurrences"] += 1
        else:
            same = {"id": f"bug{len(rows) + 1}", "source": args["p_source"], "title": args["p_title"][:200],
                    "fingerprint": args["p_fingerprint"], "detail": args["p_detail"], "severity": args["p_severity"],
                    "status": "new", "occurrences": 1}
            rows.append(same)
        return MagicMock(execute=lambda: MagicMock(data=same["id"]))

    def bug(self, source):
        return [r for r in self.tables["bug_reports"] if r["source"] == source]


def _network(seen, logs=(), runs=(), render=200):
    def handle(request):
        seen.append(request)
        url = str(request.url)
        if url.startswith(bh.RENDER_API):
            if render != 200:
                return httpx.Response(render)
            if url.startswith(f"{bh.RENDER_API}/logs"):
                return httpx.Response(200, json={"hasMore": False, "logs": list(logs)})
            return httpx.Response(200, json={"id": SERVICE, "ownerId": "tea-test"})
        if "/actions/workflows/ci.yml/runs" in url:
            return httpx.Response(200, json={"workflow_runs": list(runs)})
        if url.endswith("/runs/2/jobs"):
            return httpx.Response(200, json=JOBS_FAILED)
        if url.endswith("/runs/1/jobs"):
            return httpx.Response(200, json={"jobs": [{"id": 11, "name": "Backend Tests", "conclusion": "success", "steps": []},
                                                      {"id": 12, "name": "Frontend Lint & Typecheck", "conclusion": "skipped", "steps": []}]})
        if url.endswith("/jobs/21/logs"):
            return httpx.Response(200, text="FAILED tests/test_shop_cod_atomic.py::test_last_piece_confirmed_once - E\n")
        return httpx.Response(404)
    return httpx.MockTransport(handle)


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    monkeypatch.setattr(bh.settings, "health_render_api_key", "render-test-key")
    monkeypatch.setattr(bh.settings, "health_github_token", "github-test-token")
    monkeypatch.setattr(bh.settings, "render_service_id", SERVICE)
    monkeypatch.setattr(bh.settings, "render_git_repo_slug", "o/r")
    bh.forget_cache()


def test_it_reads_the_fifteen_minutes_that_ended_two_minutes_before_its_slot():
    seen = []
    bug_scan.scan(SLOT, db=_DB(), transport=_network(seen))
    [logs] = [r for r in seen if str(r.url).startswith(f"{bh.RENDER_API}/logs")]
    assert (logs.url.params["startTime"], logs.url.params["endTime"]) == ("2026-12-14T06:28:00Z", "2026-12-14T06:43:00Z")


def test_each_kind_of_error_is_one_bug_counted_by_how_often_it_came():
    logs = [_log(GEMINI.format(lead=LEAD_A), IN_WINDOW), _log(TAIL, IN_WINDOW), _log(GEMINI.format(lead=LEAD_B), IN_WINDOW),
            _log(META.format(trace="Aa-lbPRzgeaxcCAzXCLiaBj"), IN_WINDOW)]
    db = _DB()
    bug_scan.scan(SLOT, db=db, transport=_network([], logs=logs))
    gemini, meta = db.bug("render_log")
    assert (gemini["occurrences"], gemini["severity"]) == (2, "warning")
    assert gemini["title"].startswith("ai_reply: LLM reply failed for lead #: Client error '402 Payment Required'")
    assert (meta["occurrences"], meta["severity"]) == (1, "info")
    assert len(db.rpcs) == 2   # one call per kind, not per line


def test_a_burst_makes_an_old_normal_bug_high_and_adds_every_line():
    kind = bh.error_kind(*bh.parse_error_line(GEMINI.format(lead=LEAD_A)))
    db = _DB([{"id": "old", "source": "render_log", "title": kind["title"], "fingerprint": kind["fingerprint"],
               "detail": {}, "severity": "warning", "status": "dismissed", "occurrences": 5}])
    bug_scan.scan(SLOT, db=db, transport=_network([], logs=[_log(GEMINI.format(lead=LEAD_A), IN_WINDOW)] * 20))
    [bug] = db.bug("render_log")
    assert (bug["occurrences"], bug["severity"], bug["status"]) == (25, "critical", "dismissed")


def test_a_failed_test_run_in_the_window_is_filed_once_with_its_tests():
    db = _DB()
    runs = [{**RUN_FAILED, "updated_at": IN_WINDOW}, {**RUN_FAILED, "id": 9, "updated_at": BEFORE}]
    bug_scan.scan(SLOT, db=db, transport=_network([], runs=runs))
    [bug] = db.bug("ci_failure")
    assert bug["title"] == "Backend Tests: test_shop_cod_atomic.py::test_last_piece_confirmed_once"
    assert bug["detail"]["commit"] == "38576376" and bug["detail"]["run_url"] == "https://github.com/o/r/actions/runs/2"
    assert bug["severity"] == "warning"


def test_passing_again_closes_that_jobs_open_test_bug_and_nothing_else():
    db = _DB([
        {"id": "ci", "source": "ci_failure", "fingerprint": "ci:Backend Tests:x", "detail": {"job": "Backend Tests"},
         "status": "new", "occurrences": 1, "severity": "warning", "title": "t"},
        {"id": "fe", "source": "ci_failure", "fingerprint": "ci:Frontend:x", "detail": {"job": "Frontend Lint & Typecheck"},
         "status": "new", "occurrences": 1, "severity": "warning", "title": "t"},
        {"id": "log", "source": "render_log", "fingerprint": "log:x", "detail": {"job": "Backend Tests"},
         "status": "new", "occurrences": 1, "severity": "warning", "title": "t"},
    ])
    bug_scan.scan(SLOT, db=db, transport=_network([], runs=[{**RUN_OK, "updated_at": IN_WINDOW}]))
    status = {r["id"]: r["status"] for r in db.tables["bug_reports"]}
    assert status == {"ci": "merged", "fe": "new", "log": "new"}   # Frontend was skipped, not passed
    closed = next(r for r in db.tables["bug_reports"] if r["id"] == "ci")
    assert closed["detail"]["passed_again"] == {"commit": "45898294", "at": IN_WINDOW}


def test_without_keys_it_does_nothing_and_does_not_fail(monkeypatch):
    monkeypatch.setattr(bh.settings, "health_render_api_key", None)
    monkeypatch.setattr(bh.settings, "health_github_token", None)
    seen, db = [], _DB()
    assert bug_scan.scan(SLOT, db=db, transport=_network(seen)) == {"log_kinds": 0, "ci_filed": 0, "ci_closed": 0}
    assert seen == [] and db.rpcs == []


def test_a_refused_key_fails_the_job_after_the_other_source_is_done():
    db = _DB()
    with pytest.raises(bh.KeyRefused):
        bug_scan.scan(SLOT, db=db, transport=_network([], runs=[{**RUN_FAILED, "updated_at": IN_WINDOW}], render=401))
    assert len(db.bug("ci_failure")) == 1   # GitHub's half still ran


def test_a_test_name_with_a_phone_number_is_hidden():
    jobs = {"jobs": [{"id": 21, "name": "Backend Tests", "conclusion": "failure", "steps": [{"name": "Run pytest", "conclusion": "failure"}]}]}

    def handle(request):
        url = str(request.url)
        if "/actions/workflows/ci.yml/runs" in url:
            return httpx.Response(200, json={"workflow_runs": [{**RUN_FAILED, "updated_at": IN_WINDOW}]})
        if url.endswith("/runs/2/jobs"):
            return httpx.Response(200, json=jobs)
        if url.endswith("/jobs/21/logs"):
            return httpx.Response(200, text="FAILED tests/test_x.py::test_send[+919876543210] - E\n")
        return httpx.Response(200, json={"hasMore": False, "logs": [], "ownerId": "t"})
    db = _DB()
    bug_scan.scan(SLOT, db=db, transport=httpx.MockTransport(handle))
    assert "9876543210" not in str(db.tables["bug_reports"])


def test_a_noisy_quarter_hour_files_at_most_fifty_kinds():
    logs = [_log(f"2026-12-14 06:40:00,000 [ERROR] app.m{i}: broke", IN_WINDOW) for i in range(80)]
    db = _DB()
    bug_scan.scan(SLOT, db=db, transport=_network([], logs=logs))
    assert len(db.bug("render_log")) == bug_scan.MAX_KINDS == 50


def test_a_pass_on_an_older_commit_does_not_close_a_newer_failure():
    newer_fail = {**RUN_FAILED, "created_at": "2026-12-14T06:30:00Z", "updated_at": "2026-12-14T06:35:00Z"}
    older_pass = {**RUN_OK, "created_at": "2026-12-14T06:20:00Z", "updated_at": IN_WINDOW}
    db = _DB()
    bug_scan.scan(SLOT, db=db, transport=_network([], runs=[newer_fail, older_pass]))
    [bug] = db.bug("ci_failure")
    assert bug["status"] == "new"
