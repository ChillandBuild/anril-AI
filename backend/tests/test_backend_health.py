"""Backend health (Developer console): reads Render and GitHub with read-only keys, groups server-log errors by
kind, and hides people. Log lines below are copied from the live server log of 13-14 Dec 2026."""
import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import backend_health as bh

GEMINI = ("2026-12-14 06:24:22,368 [ERROR] app.services.ai_reply: LLM reply failed for lead {lead}: Client error "
          "'402 Payment Required' for url 'https://generativelanguage.googleapis.com/v1beta/interactions'")
TAIL = "httpx.HTTPStatusError: Client error '402 Payment Required' for url 'https://generativelanguage.googleapis.com/v1beta/interactions'"
META = ('2026-12-14 07:55:28,898 [ERROR] app.services.meta_cloud: send_template_message failed: 400 {{"error":{{"message":'
        '"(#2) Service temporarily unavailable","code":2,"type":"OAuthException","is_transient":true,"fbtrace_id":"{trace}"}}}}')
BULK = ("2026-12-14 08:01:36,225 [ERROR] app.routes.upload: Bulk-send failed for +918807172074: 400: "
        '{"error":{"message":"(#2) Service temporarily unavailable"}}')
LEAD_A, LEAD_B = "a8b6550e-392c-4967-ba92-9a5beff7e1d2", "00f4aebe-1afb-4484-a534-b886592bf879"


def _log(message, at="2026-12-14T06:24:22Z"):
    return {"id": at + message[-6:], "message": message, "timestamp": at, "labels": [{"name": "level", "value": "error"}]}


# --- reading one error line ----------------------------------------------------------------------------------------

def test_an_error_line_gives_its_module_and_text():
    assert bh.parse_error_line(GEMINI.format(lead=LEAD_A)) == (
        "app.services.ai_reply",
        f"LLM reply failed for lead {LEAD_A}: Client error '402 Payment Required' for url "
        "'https://generativelanguage.googleapis.com/v1beta/interactions'",
    )


def test_a_traceback_tail_is_skipped_so_one_failure_counts_once():
    assert bh.parse_error_line(TAIL) is None
    assert bh.parse_error_line("2026-12-14 06:24:22,368 [INFO] app.x: fine") is None


def test_the_same_error_for_two_leads_is_one_kind_and_keeps_the_status_code():
    a = bh.error_kind(*bh.parse_error_line(GEMINI.format(lead=LEAD_A)))
    b = bh.error_kind(*bh.parse_error_line(GEMINI.format(lead=LEAD_B)))
    assert a["fingerprint"] == b["fingerprint"]
    assert a["title"].startswith("ai_reply: LLM reply failed for lead #: Client error '402 Payment Required'")
    assert len(a["fingerprint"]) <= 200 and len(a["title"]) <= 200


def test_meta_errors_with_different_trace_ids_are_one_kind_and_low():
    a = bh.error_kind(*bh.parse_error_line(META.format(trace="Aa-lbPRzgeaxcCAzXCLiaBj")))
    b = bh.error_kind(*bh.parse_error_line(META.format(trace="A2o3-csDaLy8UTitC_Hy3zL")))
    assert a["fingerprint"] == b["fingerprint"]
    assert bh.severity(a, times=1) == "info"   # Meta itself says to try again


def test_a_phone_number_never_reaches_the_title_or_the_example():
    kind = bh.error_kind(*bh.parse_error_line(BULK))
    assert "8807172074" not in json.dumps(kind)
    assert "88071" not in json.dumps(kind)


def test_many_in_one_scan_is_high_otherwise_normal():
    kind = bh.error_kind(*bh.parse_error_line(GEMINI.format(lead=LEAD_A)))
    assert bh.severity(kind, times=19) == "warning"
    assert bh.severity(kind, times=20) == "critical"


def test_failed_test_names_come_from_the_pytest_log():
    log = ("2026-12-12T09:56:01Z FAILED tests/test_shop_cod_atomic.py::test_last_piece_confirmed_once - AttributeError: x\n"
           "2026-12-12T09:56:01Z FAILED tests/test_a.py::T::test_b - assert 1 == 2\n"
           "2026-12-12T09:56:02Z ===== 2 failed, 13685 passed in 146.10s =====\n")
    assert bh.failed_tests(log) == ["test_a.py::T::test_b", "test_shop_cod_atomic.py::test_last_piece_confirmed_once"]


# --- the page: Render and GitHub through a stand-in network ---------------------------------------------------------

SERVICE = "srv-test"
RUN_OK = {"id": 1, "head_sha": "45898294eeaf", "display_title": "docs(decisions): migration 399 (bug_reports) is live",
          "conclusion": "success", "status": "completed", "updated_at": "2026-12-14T09:43:21Z",
          "html_url": "https://github.com/o/r/actions/runs/1"}
RUN_FAILED = {**RUN_OK, "id": 2, "head_sha": "38576376aaaa", "conclusion": "failure", "updated_at": "2026-12-12T09:56:10Z",
              "html_url": "https://github.com/o/r/actions/runs/2"}
JOBS_FAILED = {"jobs": [
    {"id": 21, "name": "Backend Tests", "conclusion": "failure",
     "steps": [{"name": "Run pytest", "conclusion": "failure"}, {"name": "Checkout code", "conclusion": "success"}]},
    {"id": 22, "name": "Frontend Lint & Typecheck", "conclusion": "success", "steps": []},
]}


def _network(seen, render=200, github=200, runs=(RUN_OK,), logs=None):
    logs = [_log(GEMINI.format(lead=LEAD_A)), _log(TAIL), _log(GEMINI.format(lead=LEAD_B), "2026-12-14T06:33:02Z"),
            _log(BULK, "2026-12-14T08:01:36Z")] if logs is None else logs

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        url = str(request.url)
        if url.startswith(bh.RENDER_API):
            if render != 200:
                return httpx.Response(render, json={"message": "unauthorized"})
            if f"/services/{SERVICE}/deploys" in url:
                return httpx.Response(200, json=[
                    {"deploy": {"id": "d2", "status": "live", "commit": {"id": "45898294eeaf", "message": "docs: 399 live\n\nbody"},
                                "createdAt": "2026-12-14T09:34:40Z", "finishedAt": "2026-12-14T09:36:10Z"}, "cursor": "c"},
                    {"deploy": {"id": "d1", "status": "build_failed", "commit": {"id": "be7d36eb0000", "message": "fix"},
                                "createdAt": "2026-12-14T09:08:46Z", "finishedAt": "2026-12-14T09:10:16Z"}, "cursor": "c"},
                ])
            if f"/services/{SERVICE}/events" in url:
                return httpx.Response(200, json=[
                    {"event": {"type": "server_available", "timestamp": "2026-12-14T09:39:56Z", "details": {}}},
                    {"event": {"type": "server_failed", "timestamp": "2026-12-14T09:39:36Z",
                               "details": {"reason": {"evicted": False, "unhealthy": "HTTP health check failed (timed out after 5 seconds)"}}}},
                    {"event": {"type": "server_failed", "timestamp": "2026-12-13T01:00:00Z",
                               "details": {"reason": {"oomKilled": {"memoryLimit": "512Mi"}}}}},
                ])
            if url.startswith(f"{bh.RENDER_API}/services/{SERVICE}"):
                return httpx.Response(200, json={"id": SERVICE, "ownerId": "tea-test"})
            if url.startswith(f"{bh.RENDER_API}/logs"):
                return httpx.Response(200, json={"hasMore": False, "logs": logs})
        if url.startswith(bh.GITHUB_API):
            if github != 200:
                return httpx.Response(github, json={"message": "Bad credentials"})
            if "/actions/workflows/ci.yml/runs" in url:
                return httpx.Response(200, json={"workflow_runs": list(runs)})
            if url.endswith("/runs/2/jobs"):
                return httpx.Response(200, json=JOBS_FAILED)
            if url.endswith("/jobs/21/logs"):
                return httpx.Response(200, text="2026-12-12T09:56:01Z FAILED tests/test_shop_cod_atomic.py::test_last_piece_confirmed_once - E\n")
        return httpx.Response(404)
    return httpx.MockTransport(handle)


@pytest.fixture
def keys(monkeypatch):
    monkeypatch.setattr(bh.settings, "health_render_api_key", "render-test-key")
    monkeypatch.setattr(bh.settings, "health_github_token", "github-test-token")
    monkeypatch.setattr(bh.settings, "render_service_id", SERVICE)
    monkeypatch.setattr(bh.settings, "render_git_repo_slug", "o/r")
    bh.forget_cache()
    yield
    bh.forget_cache()


NOW = bh.parse_time("2026-12-14T09:45:00Z")


def test_the_page_shows_what_is_live_restarts_tests_and_grouped_errors(keys):
    seen = []
    out = bh.overview(now=NOW, transport=_network(seen))
    server = out["server"]
    assert server["problem"] is None
    assert server["live"] == {"commit": "45898294", "message": "docs: 399 live", "since": "2026-12-14T09:36:10Z"}
    assert server["restarts"] == [{"at": "2026-12-14T09:39:36Z", "reason": "HTTP health check failed (timed out after 5 seconds)",
                                   "back_at": "2026-12-14T09:39:56Z"}]  # the 13 Dec one is older than 24 h
    assert [(t["kind"], t["text"] if t["kind"] == "restart" else t["status"]) for t in server["timeline"]] == [
        ("restart", "HTTP health check failed (timed out after 5 seconds)"), ("deploy", "live"), ("deploy", "failed"),
        ("restart", "ran out of memory")]
    assert out["tests"]["run"]["conclusion"] == "success" and out["tests"]["run"]["sha"] == "45898294"
    kinds = out["errors"]["kinds"]
    assert [(k["title"][:24], k["count"]) for k in kinds] == [("ai_reply: LLM reply fail", 2), ("upload: Bulk-send failed", 1)]
    assert kinds[0]["first"] == "2026-12-14T06:24:22Z" and kinds[0]["last"] == "2026-12-14T06:33:02Z"
    assert (out["errors"]["total_kinds"], out["errors"]["lines"], out["errors"]["high"]) == (2, 3, 0)
    assert "8807172074" not in json.dumps(out)
    render_calls = [r for r in seen if str(r.url).startswith(bh.RENDER_API)]
    assert all(r.headers["authorization"] == "Bearer render-test-key" for r in render_calls)
    assert all(r.method == "GET" for r in seen)  # read only, always


def test_a_failed_run_names_the_job_step_and_tests(keys):
    out = bh.overview(now=NOW, transport=_network([], runs=(RUN_FAILED,)))
    assert out["tests"]["run"]["failed"] == [
        {"job": "Backend Tests", "steps": ["Run pytest"], "tests": ["test_shop_cod_atomic.py::test_last_piece_confirmed_once"]}]


def test_a_missing_key_says_so_and_the_other_half_still_works(keys, monkeypatch):
    monkeypatch.setattr(bh.settings, "health_render_api_key", None)
    seen = []
    out = bh.overview(now=NOW, transport=_network(seen))
    assert "HEALTH_RENDER_API_KEY" in out["server"]["problem"]
    assert "HEALTH_RENDER_API_KEY" in out["errors"]["problem"]
    assert out["tests"]["problem"] is None and out["tests"]["run"]["sha"] == "45898294"
    assert not [r for r in seen if str(r.url).startswith(bh.RENDER_API)]


def test_a_refused_key_is_named_without_showing_it(keys):
    out = bh.overview(now=NOW, transport=_network([], render=401, github=401))
    assert "refused" in out["server"]["problem"] and "refused" in out["tests"]["problem"]
    assert "render-test-key" not in json.dumps(out) and "github-test-token" not in json.dumps(out)


def test_the_page_is_cached_for_a_minute(keys):
    seen = []
    bh.overview(now=NOW, transport=_network(seen))
    calls = len(seen)
    bh.overview(now=NOW, transport=_network(seen))
    assert len(seen) == calls


# --- found by checking real lines (15 Dec) -------------------------------------------------------------------------

def test_a_key_in_a_url_never_reaches_the_example_or_title():
    line = ("2026-12-14 06:24:22,368 [ERROR] app.services.meta_ads: insights failed: Client error '400 Bad Request' for url "
            "'https://graph.facebook.com/v21.0/act_1/insights?access_token=EAAGm0PX4ZCpsBAKZBZAzxyQ&fields=spend'")
    kind = bh.error_kind(*bh.parse_error_line(line))
    assert "EAAG" not in json.dumps(kind) and "access_token" not in json.dumps(kind)


def test_code_names_stay_readable_and_keep_kinds_apart():
    meta = bh.error_kind(*bh.parse_error_line(META.format(trace="Aa-lbPRzgeaxcCAzXCLiaBj")))
    assert meta["title"].startswith("meta_cloud: send_template_message failed: 400")
    other = bh.error_kind(*bh.parse_error_line(META.format(trace="x").replace("send_template_message", "send_interactive_message")))
    assert other["fingerprint"] != meta["fingerprint"]


def test_a_failed_job_line_is_skipped_because_the_job_failure_is_already_a_bug():
    line = "2026-12-11 14:21:25,693 [ERROR] procrastinate.worker: Job scheduled-broadcasts[813433](timestamp=1796998860) ended with status: Error, lasted 14.296 s"
    assert bh.parse_error_line(line) is None
    assert bh.parse_error_line("2026-12-12 19:44:17,405 [ERROR] procrastinate.worker.worker: Task was not found") == (
        "procrastinate.worker.worker", "Task was not found")


def test_the_page_shows_high_when_one_quarter_hour_had_twenty(keys):
    burst = [_log(GEMINI.format(lead=LEAD_A), f"2026-12-14T06:3{i % 10}:{i:02d}Z") for i in range(20)]
    out = bh.overview(now=NOW, transport=_network([], logs=burst))
    [kind] = out["errors"]["kinds"]
    assert (kind["count"], kind["severity"]) == (20, "critical")


def test_only_error_lines_are_asked_for_newest_first_on_the_page(keys):
    seen = []
    bh.overview(now=NOW, transport=_network(seen))
    [logs] = [r for r in seen if str(r.url).startswith(f"{bh.RENDER_API}/logs")]
    assert logs.url.params["text"] == "*[ERROR]*" and logs.url.params["direction"] == "backward"


def test_a_password_in_a_url_and_a_short_code_never_reach_the_bug():
    line = ("2026-12-14 06:24:22,368 [ERROR] app.services.otp: send failed for code 482913: Client error '500' for url "
            "'https://admin:hunter2@sms.example.com/send?to=1'")
    kind = bh.error_kind(*bh.parse_error_line(line))
    text = json.dumps(kind)
    assert "hunter2" not in text and "482913" not in text


def test_high_is_counted_in_the_scans_own_quarter_hours(keys):
    # The scan reads :43 to :58. 10 lines at 06:44-06:49 and 10 at 06:50-06:57 are one scan's 20 lines.
    burst = [_log(GEMINI.format(lead=LEAD_A), f"2026-12-14T06:{44 + i % 14}:{i:02d}Z") for i in range(20)]
    out = bh.overview(now=NOW.replace(hour=7, minute=30), transport=_network([], logs=burst))
    assert out["errors"]["kinds"][0]["severity"] == "critical"


def test_a_deploy_without_a_commit_does_not_blank_the_server_tile(keys, monkeypatch):
    real = httpx.MockTransport.handle_request

    def no_commit(self, request):
        response = real(self, request)
        if f"/services/{SERVICE}/deploys" in str(request.url):
            return httpx.Response(200, json=[{"deploy": {"id": "d3", "status": "live", "commit": None,
                                                         "createdAt": "2026-12-14T09:34:40Z", "finishedAt": None}}])
        return response
    monkeypatch.setattr(httpx.MockTransport, "handle_request", no_commit)
    out = bh.overview(now=NOW, transport=_network([]))
    assert out["server"]["problem"] is None
    assert out["server"]["live"] == {"commit": "", "message": "", "since": "2026-12-14T09:34:40Z"}
