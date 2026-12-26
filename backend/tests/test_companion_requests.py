"""companion-dashboard T11: the public API request log and the Requests page.
One row per public call once the business is known, written after the response; no message text;
a failing insert never fails the chat; every read is tenant-filtered."""
import json
import logging
from datetime import datetime, timedelta, timezone

import pytest

from app.companion import store
from tests.test_companion_chat_api import DASH, PUB, SECRET_TEXT, bearer, counted, env, signed  # noqa: F401


def _chat(env, **extra):  # noqa: F811
    return env.client.post(f"{PUB}/chat", headers=bearer(env.key),
                           json={"companion_id": env.live["id"], "user_id": "48213", "message": SECRET_TEXT, **extra})


def test_a_server_chat_logs_one_row_without_the_message(env):  # noqa: F811
    r = _chat(env)
    assert r.status_code == 200
    rows = env.db.rows("companion_request_log")
    assert len(rows) == 1
    row = rows[0]
    assert (row["tenant_id"], row["companion_id"], row["kind"], row["external_user_id"], row["status"]) == \
        ("t1", env.live["id"], "chat", "48213", 200)
    assert isinstance(row["ms"], int) and row["ms"] >= 0
    assert SECRET_TEXT not in json.dumps(row) and "Vanakkam" not in json.dumps(row)


def test_widget_calls_and_engine_errors_are_logged_with_their_status(env):  # noqa: F811
    assert env.client.post(f"{PUB}/widget/chat", json={**signed(env), "message": "hi"}).status_code == 200
    r = env.client.post(f"{PUB}/widget/chat", json={**signed(env, cid=env.draft["id"]), "message": "hi"})
    assert r.status_code >= 400
    kinds = [(x["kind"], x["status"]) for x in env.db.rows("companion_request_log")]
    assert kinds[0] == ("widget_chat", 200) and kinds[1] == ("widget_chat", r.status_code)


def test_calls_rejected_before_the_business_is_known_are_not_logged(env):  # noqa: F811
    r = env.client.post(f"{PUB}/chat", headers=bearer("acs_live_wrong"),
                        json={"companion_id": env.live["id"], "user_id": "48213", "message": "hi"})
    assert r.status_code == 401
    assert env.db.rows("companion_request_log") == []


def test_a_failing_insert_does_not_fail_the_chat(env, monkeypatch, caplog):  # noqa: F811
    async def boom(row):
        raise RuntimeError(f"relation companion_request_log does not exist {SECRET_TEXT}")
    monkeypatch.setattr(store, "log_request", boom)
    caplog.set_level(logging.DEBUG)
    r = _chat(env)
    assert r.status_code == 200 and r.json()["text"] == "Vanakkam Karthik!"
    assert "request log insert failed (RuntimeError)" in caplog.text
    assert SECRET_TEXT not in caplog.text


def test_requests_page_is_tenant_filtered_and_hides_foreign_ids(env):  # noqa: F811
    _chat(env)
    _chat(env, companion_id=env.other["id"])      # another business's character: logged as an error
    env.db.add("companion_request_log", tenant_id="t2", companion_id=env.other["id"], kind="chat",
               external_user_id="x", status=200, ms=5, created_at=datetime.now(timezone.utc).isoformat())
    body = env.client.get(f"{DASH}/requests").json()
    assert body["total"] == 2 and body["errors"] == 1
    names = [(r["companion_name"], r["companion_id"], r["status"]) for r in body["requests"]]
    assert ("Jothidar AI", env.live["id"], 200) in names
    foreign = next(r for r in body["requests"] if r["status"] != 200)
    assert foreign["companion_id"] is None and foreign["companion_name"] is None
    assert all(r["external_user_id"] != "x" for r in body["requests"])


def test_filters_days_and_daily_counts(env):  # noqa: F811
    now = datetime.now(timezone.utc)
    add = lambda kind, status, ago: env.db.add(  # noqa: E731
        "companion_request_log", tenant_id="t1", companion_id=env.live["id"], kind=kind, external_user_id="48213",
        status=status, ms=100 * (status // 100), created_at=(now - timedelta(days=ago)).isoformat())
    add("chat", 200, 0)
    add("widget_chat", 200, 1)
    add("widget_chat", 503, 1)
    add("chat", 200, 10)                           # outside the default 7 days
    body = env.client.get(f"{DASH}/requests").json()
    assert body["total"] == 3 and body["errors"] == 1 and body["median_ms"] == 200
    assert [(d["ok"], d["error"]) for d in body["daily"]] == [(1, 1), (1, 0)]
    assert env.client.get(f"{DASH}/requests?days=30").json()["total"] == 4
    assert env.client.get(f"{DASH}/requests?kind=widget_chat").json()["total"] == 2
    assert env.client.get(f"{DASH}/requests?status=error").json()["total"] == 1
    assert env.client.get(f"{DASH}/requests?status=ok&kind=chat").json()["total"] == 1


@pytest.mark.parametrize("query", ["kind=email", "status=maybe", "days=0", "days=31"])
def test_bad_filters_are_422(env, query):  # noqa: F811
    assert env.client.get(f"{DASH}/requests?{query}").status_code == 422


def test_connected_chat_records_numeric_diagnostics_without_prompt_contents(env, monkeypatch):
    from app.companion import engine, request_diagnostics
    from app.services import token_meter

    class Memory:
        async def context_for(self, *args, **kwargs):
            token_meter.record_embedding_tokens(None, "embed_test", "fake", "embedding-model", 8)
            request_diagnostics.retrieved(3, prepared=1)
            return "synthetic private memory"

        async def record_turn(self, *args):
            pass

    async def reply(messages, **kwargs):
        assert "synthetic private memory" in messages[0]["content"]
        token_meter.record_tokens(None, "test", "fake", "llm-model", 31, 10)
        return "[mood: warm] synthetic private reply"

    monkeypatch.setattr(engine, "_provider", lambda companion: Memory())
    monkeypatch.setattr(engine, "_schedule_memory", lambda *args: None)
    monkeypatch.setattr(engine.ai_reply, "_llm_chat", reply)
    assert _chat(env).status_code == 200

    log = env.client.get(f"{DASH}/requests").json()["requests"]
    assert len(log) == 1
    diagnostics = log[0]["diagnostics"]
    assert diagnostics["version"] == 1 and diagnostics["outcome"] == "done"
    assert {"setup", "agent_lookup", "slot_wait", "memory_retrieval", "prompt_build",
            "reply_generation", "reply_finalize", "save_exchange", "memory_write"} <= diagnostics["stages_ms"].keys()
    assert all(type(ms) is int and ms >= 0 for ms in diagnostics["stages_ms"].values())
    assert diagnostics["failed_stages"] == []
    assert diagnostics["memory"] == {"retrieved_count": 3, "supplied_count": 1, "supplied": True}
    assert diagnostics["usage"] == {
        "calls": 2, "calls_with_usage": 2, "input_tokens": 31, "output_tokens": 10, "embedding_tokens": 8,
    }
    serialized = json.dumps(log)
    for private in (SECRET_TEXT, "synthetic private memory", "synthetic private reply", "embedding-model", "llm-model"):
        assert private not in serialized


def test_failed_generation_records_fallback_even_when_http_is_successful(env, monkeypatch):
    from app.companion import engine
    from app.services import token_meter

    async def reply(*args, **kwargs):
        token_meter.record_tokens(None, "test", "fake", "llm-model", None, None)
        raise ValueError("synthetic private provider error")

    monkeypatch.setattr(engine.ai_reply, "_llm_chat", reply)
    assert _chat(env).status_code == 200
    row = env.db.rows("companion_request_log")[0]
    diagnostics = row["diagnostics"]
    assert diagnostics["outcome"] == "error"
    assert diagnostics["failure_code"] == "reply_unavailable"
    assert diagnostics["failed_stages"] == ["reply_generation"]
    assert diagnostics["usage"] == {"calls": 1, "calls_with_usage": 0}
    assert "save_exchange" not in diagnostics["stages_ms"]
    assert "synthetic private provider error" not in json.dumps(row)


def test_tool_pause_and_continue_have_separate_diagnostics(env):
    from tests.test_companion_chat_api import CHART, GET_CHART, call

    env.state["script"] = [("", [call()]), ("[mood: warm] Done.", [])]
    first = _chat(env, tools=[GET_CHART.model_dump()]).json()
    done = env.client.post(f"{PUB}/chat/continue", headers=bearer(env.key), json={
        "user_id": "48213", "turn_id": first["turn_id"], "results": [{"id": "call_1", "output": CHART}],
    })
    assert done.status_code == 200
    pause, resumed = env.db.rows("companion_request_log")
    assert [row["diagnostics"]["outcome"] for row in (pause, resumed)] == ["tool_call", "done"]
    assert resumed["companion_id"] == env.live["id"]
    assert "memory_retrieval" in pause["diagnostics"]["stages_ms"]
    assert "memory_retrieval" not in resumed["diagnostics"]["stages_ms"]
    assert SECRET_TEXT not in json.dumps([pause, resumed])


@pytest.mark.parametrize("widget", [False, True])
def test_failed_tool_continuation_is_logged_and_observed_without_counting(env, counted, monkeypatch, widget):
    from app.companion import reply_failure
    from tests.test_companion_chat_api import CHART, GET_CHART, call

    observed = []
    monkeypatch.setattr(reply_failure, "observe", lambda *args: observed.append(args))
    env.state["script"] = [("", [call()]), ("", [])]
    url = f"{PUB}/widget/chat" if widget else f"{PUB}/chat"
    headers = {} if widget else bearer(env.key)
    auth = signed(env) if widget else {"user_id": "48213"}
    pause = env.client.post(url, headers=headers, json={
        **auth, "companion_id": env.live["id"], "message": SECRET_TEXT, "tools": [GET_CHART.model_dump()],
    })
    assert pause.json()["status"] == "tool_call"

    done = env.client.post(f"{url}/continue", headers=headers, json={
        **auth, "turn_id": pause.json()["turn_id"], "results": [{"id": "call_1", "output": CHART}],
    })
    assert done.status_code == 200 and done.json()["status"] == "done"
    if widget:
        assert "reason" not in done.json()
    else:
        assert done.json()["reason"] == "ai_empty_reply"
    assert counted == []
    assert observed == [("t1", env.live["id"], "ai_empty_reply")]
    resumed = env.db.rows("companion_request_log")[-1]
    assert resumed["companion_id"] == env.live["id"]
    assert resumed["diagnostics"]["outcome"] == "error"
    assert resumed["diagnostics"]["failure_code"] == "reply_unavailable"


def test_finalization_fallback_without_a_reason_does_not_count_or_reset_the_failure_streak(
    env, counted, monkeypatch,
):
    from app.companion import reply_failure, request_diagnostics
    from app.routes import companion_public

    observed = []
    monkeypatch.setattr(reply_failure, "observe", lambda *args: observed.append(args))

    async def revoked_pilot(*args, **kwargs):
        request_diagnostics.failed("reply_finalize", "reply_unavailable")
        return {"status": "done", "reason": None}

    monkeypatch.setattr(companion_public, "_reply", revoked_pilot)
    response = _chat(env)
    assert response.status_code == 200 and response.json()["reason"] is None
    assert counted == []
    assert observed == []
    diagnostics = env.db.rows("companion_request_log")[0]["diagnostics"]
    assert diagnostics["outcome"] == "error"
    assert diagnostics["failure_code"] == "reply_unavailable"
    assert diagnostics["failed_stages"] == ["reply_finalize"]


def test_request_read_omits_old_or_unrecognized_diagnostic_fields(env):
    for diagnostic in (None, {"version": 1, "outcome": "done", "raw_memory": SECRET_TEXT,
                              "memory": {"supplied_count": 2, "memory_ids": [SECRET_TEXT]},
                              "stages_ms": {"reply_generation": 42, "prompt": SECRET_TEXT},
                              "failure_code": SECRET_TEXT}):
        env.db.add("companion_request_log", tenant_id="t1", companion_id=env.live["id"], kind="chat",
                   external_user_id="x", status=200, ms=50, created_at=datetime.now(timezone.utc).isoformat(),
                   diagnostics=diagnostic)
    recent, old = env.client.get(f"{DASH}/requests").json()["requests"]
    assert old["diagnostics"] is None
    assert recent["diagnostics"] == {
        "version": 1, "outcome": "done", "memory": {"supplied_count": 2}, "stages_ms": {"reply_generation": 42},
    }


def test_request_log_falls_back_if_diagnostics_column_is_missing(env, monkeypatch):
    from postgrest import APIError

    original_table = env.db.table
    selections, inserts = [], []

    def before_migration(name):
        table = original_table(name)
        if name != "companion_request_log":
            return table
        original_select, original_insert = table.select, table.insert

        def select(columns):
            selections.append(columns)
            if "diagnostics" in columns:
                raise APIError({"code": "42703", "message": "column diagnostics does not exist"})
            return original_select(columns)

        def insert(row):
            inserts.append(row)
            if "diagnostics" in row:
                raise APIError({"code": "PGRST204", "message": "diagnostics is missing from the schema cache"})
            return original_insert(row)

        monkeypatch.setattr(table, "select", select)
        monkeypatch.setattr(table, "insert", insert)
        return table

    monkeypatch.setattr(env.db, "table", before_migration)
    assert _chat(env).status_code == 200
    assert len(inserts) == 2
    assert "diagnostics" in inserts[0] and "diagnostics" not in inserts[1]
    rows = env.client.get(f"{DASH}/requests").json()["requests"]
    assert len(rows) == 1 and rows[0]["diagnostics"] is None
    assert sum("diagnostics" in columns for columns in selections) == 1
