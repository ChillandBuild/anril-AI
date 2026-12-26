"""Disposable PostgreSQL integration test; no external database is contacted."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
DRAFT = ROOT / 'supabase/migrations_draft'


def test_disposable_postgres_staging(monkeypatch):
    bins = [shutil.which(x) for x in ('initdb', 'pg_ctl', 'psql')]
    if not all(bins):
        pytest.skip('PostgreSQL binaries unavailable')
    initdb, pgctl, psql = bins
    with tempfile.TemporaryDirectory(prefix='mem0pg-', dir='/tmp') as tmp:
        data = os.path.join(tmp, 'data')
        subprocess.run([initdb, '-D', data, '-A', 'trust', '-E', 'UTF8', '--no-locale'], check=True, capture_output=True)
        startup = subprocess.run([pgctl, '-D', data, '-o', f"-k {tmp} -c listen_addresses=''", '-l', os.path.join(tmp, 'log'), 'start'], capture_output=True)
        assert startup.returncode == 0, (startup.stderr, Path(tmp, 'log').read_text())
        def sql(statement):
            return subprocess.run([psql, '-X', '-h', tmp, '-d', 'postgres', '-v', 'ON_ERROR_STOP=1', '-Atc', statement], check=True, capture_output=True, text=True).stdout
        def file(name):
            subprocess.run([psql, '-X', '-h', tmp, '-d', 'postgres', '-v', 'ON_ERROR_STOP=1', '-f', str(DRAFT / name)], check=True, capture_output=True)
        try:
            sql('CREATE ROLE anon; CREATE ROLE authenticated; CREATE ROLE trusted; CREATE ROLE other_tenant; CREATE ROLE service_role BYPASSRLS;')
            file('DRAFT_mem0_native_runtime.sql')
            assert sql("SELECT has_table_privilege('anon','mem0_native_memories_meta','SELECT'), has_function_privilege('authenticated','mem0_native_hard_delete_scope(text,text,text,text,text,text,text)','EXECUTE')").strip() == 'f|f'
            sql("INSERT INTO mem0_native_role_tenants VALUES ('trusted','a'), ('other_tenant','b')")
            sql('GRANT SELECT,INSERT,UPDATE,DELETE ON mem0_native_memories_meta, mem0_native_ingest_queue, mem0_native_history_audit, mem0_shared_preferences, mem0_spend_ledger_refs TO trusted,other_tenant; GRANT SELECT ON mem0_native_role_tenants TO trusted,other_tenant; GRANT EXECUTE ON FUNCTION mem0_native_hard_delete_scope(TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT) TO trusted')
            sql("SET ROLE trusted; SET app.tenant_id='a'; INSERT INTO mem0_native_memories_meta(memory_id,environment,tenant_id,client_id,user_id,profile_id,agent_id) VALUES ('m','dev','a','c','u','p','g'); INSERT INTO mem0_native_ingest_queue(environment,tenant_id,client_id,user_id,profile_id,agent_id,external_message_id,payload_messages,last_error) VALUES ('dev','a','c','u','p','g','msg','[]','secret');")
            sql("SET ROLE other_tenant; SET app.tenant_id='b'; INSERT INTO mem0_native_memories_meta(memory_id,environment,tenant_id,client_id,user_id,profile_id,agent_id) VALUES ('m','dev','b','c','u','p','g')")
            with pytest.raises(subprocess.CalledProcessError):
                sql("SET ROLE trusted; UPDATE mem0_native_role_tenants SET tenant_id='b'")
            assert sql("SET ROLE trusted; SELECT count(*) FROM mem0_native_role_tenants").splitlines()[-1] == '1'
            assert sql("SELECT has_table_privilege('service_role','mem0_native_memories_meta','SELECT')").strip() == 'f'
            assert sql("SET ROLE trusted; SET app.tenant_id='b'; SELECT count(*) FROM mem0_native_memories_meta").splitlines()[-1] == '0'
            with pytest.raises(subprocess.CalledProcessError):
                sql("SET ROLE trusted; SET app.tenant_id='b'; SELECT mem0_native_hard_delete_scope('dev','b','c','u')")
            sql("SET ROLE trusted; SET app.tenant_id='a'; SELECT mem0_native_hard_delete_scope('dev','a','c','u')")
            assert sql("SET ROLE trusted; SET app.tenant_id='a'; SELECT state, payload_messages IS NULL, last_error IS NULL FROM mem0_native_ingest_queue").splitlines()[-1] == 'erased|t|t'
            assert sql("SET ROLE trusted; SET app.tenant_id='a'; SELECT count(*) FROM mem0_native_memories_meta").splitlines()[-1] == '0'
            assert sql("SET ROLE other_tenant; SET app.tenant_id='b'; SELECT count(*) FROM mem0_native_memories_meta").splitlines()[-1] == '1'
            file('DRAFT_memory_lab_events.sql')
            sql("ALTER ROLE trusted LOGIN; ALTER ROLE other_tenant LOGIN; GRANT SELECT, INSERT (tenant_id,payload) ON anril_memory_lab_events TO trusted,other_tenant")
            sql("GRANT DELETE ON anril_memory_lab_events TO trusted,other_tenant; GRANT SELECT, INSERT(tenant_id,kind,identifier) ON anril_lab_erased TO trusted,other_tenant")
            _check_feed(tmp, monkeypatch, sql)
            sql("""INSERT INTO anril_memory_lab_events (tenant_id, payload, created_at)
                   SELECT tenant_id, payload, now() - interval '8 days'
                   FROM anril_memory_lab_events CROSS JOIN generate_series(1,5001) WHERE id=1""")
            assert sql("SELECT count(*) FROM anril_memory_lab_events").strip() == "5003"
            file("DRAFT_memory_lab_retention.sql")
            assert sql("SELECT count(*) FROM anril_memory_lab_events").strip() == "2"
            _check_erasure(tmp, monkeypatch)
            _check_contract(sql)
            file('DRAFT_memory_lab_events_rollback.sql')
            file('DRAFT_memory_lab_events_rollback.sql')
            file('DRAFT_mem0_native_runtime_rollback.sql')
            file('DRAFT_mem0_native_runtime_rollback.sql')
        finally:
            subprocess.run([pgctl, '-D', data, 'stop', '-m', 'fast'], check=True, capture_output=True)


def _check_feed(tmp, monkeypatch, sql):
    import json
    from app.companion import memory_lab as lab
    from tests.unified_memory_fakes import scope
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.routes.developer import router
    from app.dependencies.developer import get_developer

    monkeypatch.setenv("MEMORY_LAB_READERS", '{"a":["dev"],"b":["dev"]}')
    monkeypatch.setenv("MEMORY_LAB_EVENTS", "1")
    monkeypatch.setenv("MEMORY_LAB_EVENT_KEY", "x" * 32)
    dsns = {k: f"host={tmp} dbname=postgres user={v}" for k, v in (("a", "trusted"), ("b", "other_tenant"))}
    monkeypatch.setenv("MEMORY_LAB_TENANTS", json.dumps(dsns))
    with lab.chat("a", "owner-test:private"):
        for stage in ("writer", "storage"):
            lab.emit(scope("a"), "ninai", stage, "passed", configuration="unified", message="private")
    lab._queue.join()
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_developer] = lambda: {"user_id": "dev"}
    with TestClient(app) as client:
        url = "/memory-lab/events?tenant_id=a&limit=1"
        page = client.get(url).json()
        assert page["hasMore"] and page["events"][0]["stage"] == "writer"
        assert "private" not in str(page)
        page2 = client.get(url + "&after=" + page["nextCursor"]).json()
        assert not page2["hasMore"] and page2["events"][0]["stage"] == "storage"
        assert client.get("/memory-lab/events?tenant_id=b").json()["events"] == []
        monkeypatch.setenv("MEMORY_LAB_TENANTS", json.dumps({"b": dsns["a"]}))
        assert client.get("/memory-lab/events?tenant_id=b").status_code == 503
    assert sql("SET ROLE other_tenant; SET app.tenant_id='a'; SELECT count(*) FROM anril_memory_lab_events").splitlines()[-1] == "0"
    assert sql("SELECT has_table_privilege('service_role','anril_memory_lab_events','SELECT')").strip() == "f"


def _check_erasure(tmp, monkeypatch):
    import json
    from app.companion import memory_lab as lab
    from tests.unified_memory_fakes import scope
    monkeypatch.setenv("MEMORY_LAB_TENANTS", json.dumps({
        k: f"host={tmp} dbname=postgres user={role}" for k, role in (("a","trusted"),("b","other_tenant"))}))
    pending = []
    with monkeypatch.context() as patch:
        patch.setattr(lab, "_enqueue", pending.append)
        for tenant, conversation in (("a","first"),("a","second"),("b","first")):
            with lab.chat(tenant, "owner-test:sensitive"):
                lab.emit(scope(tenant, conversation=conversation), "ninai", "final_reply", "passed",
                         configuration="card_v2", message=conversation)
                lab.emit(scope(tenant, conversation=None), "ninai", "retrieval", "passed", configuration="card_v2")
        for row in pending[:]:
            lab.write_event(row)
        lab._recent.clear()  # Simulate a new save worker.
        origin, cid = lab.lookup_origin("a", "a1", "first")
        lab.emit(scope("a", conversation=None), "ninai", "storage", "passed", message="first",
                 configuration="card_v2", origin=origin, conversation_hash=cid, memory="m")
        assert pending[-1]["traceId"] == pending[0]["traceId"]
        lab.erase("a", conversations=["first"])
        with lab.chat("a", "owner-test:late"):
            lab.emit(scope("a", conversation=None), "ninai", "retrieval", "passed", configuration="card_v2")
        lab.write_event(pending[-1])
        assert pending[-1]["traceId"] not in {e["traceId"] for e in lab.read_page("a", 0, 100)["events"]}
        pending.pop()
        for row in (pending[0], pending[1], pending[-1]):
            lab.write_event(row)
        page = lab.read_page("a", 0, 100)["events"]
        assert pending[0]["traceId"] not in {r["traceId"] for r in page}
        assert pending[2]["traceId"] in {r["traceId"] for r in page}
        assert len(lab.read_page("b", 0, 100)["events"]) == 2
        lab.erase("a", agent="a1")
        assert not lab.read_page("a", 0, 100)["events"]
        lab.erase("b", tenant_wide=True)
        assert not lab.read_page("b", 0, 100)["events"]


def _check_contract(sql):
    from app.companion import memory_lab as lab
    import json
    for engine, stages in lab._STAGES.items():
        records = []
        for stage in stages:
            record = dict(tenantId="a", engine=engine, contractVersion=lab.VERSION, stage=stage,
                          chatSource="playground", traceId="f"*32, at="2026-12-22T00:00:00+00:00",
                          outcome="failed", error={"code":"writer_failed","message":"writer_failed"},
                          memoryId="a"*32, agentId="b"*32, conversationId="c"*32, messageId="d"*32,
                          modelId="google/gemini-2.5-flash", tokens={"input":0,"output":None,"cached":None},
                          billingOperationId="f"*32+"-semantic", latencyMs=10)
            if engine == "ninai":
                record["configurationVersion"] = "unified"
                assert set(record) == lab.FIELDS
            lab._check_row(record, "a")
            records.append("('a','" + json.dumps(record) + "')")
        sql("INSERT INTO anril_memory_lab_events(tenant_id,payload) VALUES " + ",".join(records))
        for key, value in (("unknown", "secret"), ("stage", "fake_stage")):
            with pytest.raises(subprocess.CalledProcessError):
                sql("INSERT INTO anril_memory_lab_events(tenant_id,payload) VALUES ('a','" +
                    json.dumps({**record, key:value}) + "')")
