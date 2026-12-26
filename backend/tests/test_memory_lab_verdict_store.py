"""Verdicts in a real temporary Postgres: only a reviewer writes, and a verdict never outlives its answer."""
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from app.companion import memory_lab as lab

DRAFTS = Path(__file__).parents[1]/"supabase/migrations_draft"
psycopg = pytest.importorskip("psycopg")


def event(tenant="a", **changes):
    return dict(dict(contractVersion=lab.VERSION, tenantId=tenant, traceId="c"*32, agentId="d"*32, conversationId="e"*32,
                     stage="final_reply", engine="mem0_oss", chatSource="playground", outcome="passed",
                     at="2026-12-22T12:00:00+00:00"), **changes)


@pytest.fixture(scope="module")
def server():
    if not all(shutil.which(x) for x in ("initdb", "pg_ctl", "psql")):
        pytest.skip("PostgreSQL is not installed")
    with tempfile.TemporaryDirectory(prefix="anrilpg-", dir="/tmp") as tmp:
        run = lambda *a: subprocess.run(a, check=True, capture_output=True, text=True)
        ctl = ("pg_ctl", "-D", tmp+"/data", "-w")
        run("initdb", "-D", tmp+"/data", "-A", "trust", "-U", "owner", "-E", "UTF8", "--no-locale")
        run(*ctl, "-o", f"-k {tmp} -c listen_addresses=''", "-l", tmp+"/log", "start")

        def sql(text=None, file=None):
            return run("psql", "-X", "-h", tmp, "-d", "postgres", "-U", "owner", "-v", "ON_ERROR_STOP=1", "-At",
                       *(("-f", str(DRAFTS/file)) if file else ("-c", text))).stdout.strip()

        sql.host = tmp
        try:
            sql("CREATE ROLE anon; CREATE ROLE authenticated; CREATE ROLE service_role;"
                "CREATE ROLE app_a LOGIN; CREATE ROLE app_b LOGIN; CREATE ROLE judge_a LOGIN; CREATE ROLE judge_b LOGIN")
            for name in ("mem0_native_runtime", "memory_lab_events", "memory_lab_verdicts"):
                sql(file=f"DRAFT_{name}.sql")
            sql("INSERT INTO mem0_native_role_tenants VALUES ('app_a','a'),('app_b','b'),('judge_a','a'),('judge_b','b');"
                "GRANT SELECT ON mem0_native_role_tenants, anril_memory_lab_events, anril_lab_erased TO app_a,app_b,judge_a,judge_b;"
                "GRANT INSERT (tenant_id,payload), DELETE ON anril_memory_lab_events TO app_a,app_b;"
                "GRANT INSERT (tenant_id,kind,identifier) ON anril_lab_erased TO app_a,app_b;"
                "GRANT SELECT ON anril_memory_lab_verdicts TO app_a,app_b;"
                "GRANT INSERT (tenant_id,event_id,verdict) ON anril_memory_lab_verdicts TO judge_a,judge_b")
            yield sql
        finally:
            run(*ctl, "-m", "fast", "stop")


@pytest.fixture
def login(server, monkeypatch):
    server("TRUNCATE anril_memory_lab_events, anril_lab_erased CASCADE")
    for name, value in (("EVENTS", "1"), ("EVENT_KEY", "k"*32), ("VERDICTS", "1"), ("CONNECTED_TENANTS", "")):
        monkeypatch.setenv("MEMORY_LAB_"+name, value)
    monkeypatch.delenv("MEMORY_LAB_REVIEWS_FILE", raising=False)

    def use(kind):
        monkeypatch.setenv("MEMORY_LAB_TENANTS", json.dumps(
            {t: f"host={server.host} dbname=postgres user={kind}_{t}" for t in "ab"}))
    use("app")
    return use


def page(tenant="a"):
    return lab.read_page(tenant, 0, 100)["events"]


def test_a_verdict_shows_on_its_own_answer_and_goes_when_the_answer_goes(server, login):
    for row in (event(), event(stage="storage"), event(traceId="f"*32)):
        lab.write_event(row)
    first = page()[0]["eventId"]
    assert not any("verdict" in e for e in page())
    login("judge")
    lab.save_verdicts("a", {first: "incorrect"})
    login("app")
    assert [e.get("verdict") for e in page()] == ["incorrect", None, None]
    server(f"DELETE FROM anril_memory_lab_events WHERE id={first}")
    assert server("SELECT count(*) FROM anril_memory_lab_verdicts") == "0"


def test_erasing_a_chat_erases_its_verdict(server, login):
    row = event(conversationId=lab._hash("a", "conversationId", "chat-1"))
    lab.write_event(row)
    answer = page()[0]["eventId"]
    login("judge")
    lab.save_verdicts("a", {answer: "correct"})
    assert server("SELECT count(*) FROM anril_memory_lab_verdicts") == "1"
    login("app")
    lab.erase("a", conversations=["chat-1"])
    assert server("SELECT count(*) FROM anril_memory_lab_verdicts") == "0"


def test_the_app_and_other_clients_cannot_write_or_read_a_verdict(server, login):
    lab.write_event(event())
    mine = page()[0]["eventId"]
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        lab.save_verdicts("a", {mine: "correct"})
    login("judge")
    with pytest.raises(ValueError, match="answer"):
        lab.save_verdicts("b", {mine: "correct"})
    lab.save_verdicts("a", {mine: "correct"})
    login("app")
    with lab._db("b") as db:
        assert db.execute("SELECT count(*) FROM anril_memory_lab_verdicts").fetchone()[0] == 0
    login("judge")
    with lab._db("b") as db:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute("INSERT INTO anril_memory_lab_verdicts (tenant_id,event_id,verdict) VALUES ('a',%s,'correct')", (mine,))


def test_a_bad_batch_saves_nothing(server, login):
    for row in (event(), event(stage="storage"), event(traceId="f"*32, outcome="failed")):
        lab.write_event(row)
    answer, step, failed = [e["eventId"] for e in page()]
    login("judge")
    for bad in ({answer: "correct", step: "correct"}, {answer: "correct", failed: "correct"}, {answer: "passed"},
                {answer: "correct", "999999": "correct"}):
        with pytest.raises(ValueError):
            lab.save_verdicts("a", bad)
    assert server("SELECT count(*) FROM anril_memory_lab_verdicts") == "0"
    lab.save_verdicts("a", {answer: "correct"})
    with pytest.raises(psycopg.errors.UniqueViolation):
        lab.save_verdicts("a", {answer: "incorrect"})


def test_switched_off_the_page_never_looks_for_the_table(server, login, monkeypatch):
    lab.write_event(event())
    server("ALTER TABLE anril_memory_lab_verdicts RENAME TO elsewhere")
    try:
        monkeypatch.delenv("MEMORY_LAB_VERDICTS")
        assert "verdict" not in page()[0]
    finally:
        server("ALTER TABLE elsewhere RENAME TO anril_memory_lab_verdicts")


def test_rollback_leaves_the_event_table_working(server, login):
    lab.write_event(event())
    server(file="DRAFT_memory_lab_verdicts_rollback.sql")
    try:
        assert server("SELECT count(*) FROM anril_memory_lab_events") == "1"
        assert server("SELECT to_regclass('anril_memory_lab_verdicts') IS NULL") == "t"
    finally:
        server(file="DRAFT_memory_lab_verdicts.sql")
        server("GRANT SELECT ON anril_memory_lab_verdicts TO app_a,app_b;"
               "GRANT INSERT (tenant_id,event_id,verdict) ON anril_memory_lab_verdicts TO judge_a,judge_b")
