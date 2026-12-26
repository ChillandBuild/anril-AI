"""Forgetting, sharing and memory pauses on Postgres, with real separate processes ("two servers at once")
and the real row-level security of the release_b schema. Skipped only when no PostgreSQL with pgvector exists."""
import json
import os
import sys
import time

import psycopg
import pytest

from app.companion import release_b_pg as pg
from app.companion.lifecycle.forgetting import ForgettingStore, hash_content
from app.companion.lifecycle.runtime_router import MemoryPauseTracker
from app.companion.lifecycle.sharing import SharingStore
from tests.release_b_pg_support import spawn_racers

# A tiny memory engine that keeps its records in a JSON file, so two processes share one "engine".
ENGINE = '''
import json, os, sys, time
from dataclasses import dataclass
from datetime import datetime, timezone
from app.companion import release_b_pg as pg
from app.companion.lifecycle.forgetting import ForgettingStore
from app.companion.release_b_engines.contract import Exchange, Owner, SaveOutcome
from app.companion.release_b_engines.service import MemoryService

DIR = sys.argv[2]
@dataclass
class Rec:
    record_id: str
    text: str
class FileEngine:
    path = os.path.join(DIR, "engine.json")
    def _all(self):
        return json.load(open(self.path)) if os.path.exists(self.path) else []
    def list_records(self, owner):
        return [Rec(r["id"], r["text"]) for r in self._all() if r["user"] == owner.user_id]
    def add(self, owner, rid, text):
        json.dump(self._all() + [{"id": rid, "text": text, "user": owner.user_id}], open(self.path, "w"))
    def forget_one(self, owner, rid):
        json.dump([r for r in self._all() if r["id"] != rid], open(self.path, "w"))
    def forget_all(self, owner, all_agents=False):
        n = len(self._all()); json.dump([r for r in self._all() if r["user"] != owner.user_id], open(self.path, "w")); return n
class Cfg:
    def get_agent_config_internal(self, tenant, agent): return object()
def wait_for(name, timeout=60):
    end = time.time() + timeout
    while not os.path.exists(os.path.join(DIR, name)):
        assert time.time() < end, "timed out waiting for " + name
        time.sleep(0.02)
def flag(name): open(os.path.join(DIR, name), "w").write("x")
store = ForgettingStore(pg.PgTarget(sys.argv[1]))
engine = FileEngine()
from app.companion.lifecycle.runtime_router import MemoryPauseTracker
from app.companion.release_b_engines.jobs import JobQueue
svc = MemoryService(engines={"e": engine}, jobs=JobQueue(os.path.join(DIR, f"jobs-{os.getpid()}.sqlite3")), config_store=Cfg(), gateway=None, ledger=None,
                    forgetting=store, pause=MemoryPauseTracker(":memory:"))
owner = Owner("t1", "agent", "u1", "c1")
'''

SAVER = ENGINE + '''
# --- GO ---
said = datetime.now(timezone.utc)
ex = Exchange("x1", "FACT[Keeps a diary]", "ok", said, "Asia/Kolkata", said.date().isoformat())
# before the forget: allowed
assert not store.is_blocked("t1", "u1", source="queued_job", text=ex.user_text, item_timestamp=said).blocked
before = {r.record_id for r in engine.list_records(owner)}
flag("saver_writing")                       # the writer is running ...
wait_for("forgotten")                       # ... and the forget lands (in another process) before it finishes
engine.add(owner, "m1", "keeps a diary")    # the writer finishes and stores the memory
svc._purge_blocked(owner, "e", SaveOutcome("stored", stored_ids=["m1"]), [ex], before=before)
print(json.dumps({"left": [r.record_id for r in engine.list_records(owner)],
                  "next_save_blocked": store.is_blocked("t1", "u1", source="queued_job", text="anything",
                                                       item_timestamp=said).blocked}))
'''

FORGETTER = ENGINE + '''
# --- GO ---
wait_for("saver_writing")
svc.erase_person("t1", "u1")                # marker first (committed), then the deletes: the real service call
flag("forgotten")
print(json.dumps({"markers": [m.action_kind for m in store.list_markers("t1", "u1")]}))
'''


def test_forget_recorded_by_one_process_is_honoured_by_another_and_inflight_save_cannot_resurrect(pg_target, tmp_path):
    (tmp_path / "engine.json").write_text("[]")
    saver, forgetter = _run_two(SAVER, FORGETTER, pg_target.dsn, str(tmp_path))
    assert saver[0] == 0, saver[2][-1500:]
    assert forgetter[0] == 0, forgetter[2][-1500:]
    got = json.loads(saver[1].strip().splitlines()[-1])
    assert got["left"] == []                      # the memory written while the forget landed does not survive
    assert got["next_save_blocked"] is True       # and the saver's very next save is refused
    assert json.loads(forgetter[1].strip().splitlines()[-1])["markers"] == ["erase_all"]
    assert json.loads((tmp_path / "engine.json").read_text()) == []


def _run_two(code_a, code_b, *args):
    """Run two different programs as two processes released together."""
    import subprocess as sp
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p), "PYTHONDONTWRITEBYTECODE": "1"}
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    procs = []
    for code in (code_a, code_b):
        program = code.replace("# --- GO ---", "print('READY', flush=True)\nsys.stdin.readline()\n", 1)
        procs.append(sp.Popen([sys.executable, "-c", program, *args], stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE,
                              text=True, env=env, cwd=root))
    try:
        for p in procs:
            assert p.stdout.readline().strip() == "READY", p.stderr.read()[-1500:]
        for p in procs:
            p.stdin.write("go\n")
            p.stdin.flush()
        out = []
        for p in procs:
            o, e = p.communicate(timeout=120)
            out.append((p.returncode, o, e))
        return out
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()


# ---- sharing, tokens, pauses: what one process does the next process sees ----------------------------------------
CHILD_HEAD = '''
import json, sys
from datetime import datetime, timezone
from app.companion import release_b_pg as pg
from app.companion.lifecycle.forgetting import ForgettingStore
from app.companion.lifecycle.runtime_router import MemoryPauseTracker
from app.companion.lifecycle.sharing import SharingStore
target = pg.PgTarget(sys.argv[1])
'''
ACCESS = dict(tenant_id="t1", end_user_id="u1", profile_id="p1", source_agent_id="a", target_agent_id="b",
              data_category="prefs", purpose="reply", consent_scope="owner", sharing_enabled=True)


def _json(res):
    assert res[0] == 0, res[2][-1500:]
    return json.loads(res[1].strip().splitlines()[-1])


def test_a_sharing_grant_revoked_by_one_process_stops_access_in_the_next(pg_target):
    store = SharingStore(pg_target)
    grant = store.grant_consent(granted_by="owner", **{k: v for k, v in ACCESS.items() if k != "sharing_enabled"})
    check = CHILD_HEAD + f'''
# --- GO ---
d = SharingStore(target).check_access(**{ACCESS!r})
print(json.dumps([d.allowed, d.reason]))
'''
    assert _json(spawn_racers(check, 1, pg_target.dsn)[0]) == [True, "authorized"]
    store.revoke_grant(tenant_id="t1", grant_id=grant.grant_id, revoked_by="owner")
    assert _json(spawn_racers(check, 1, pg_target.dsn)[0]) == [False, "grant_revoked_or_expired"]
    # five processes register the same pointer at once: one row, one id
    reg = CHILD_HEAD + '''
# --- GO ---
r = SharingStore(target).register_reference(tenant_id="t1", end_user_id="u1", profile_id="p1", source_agent_id="a",
                                            source_memory_id="m1", data_category="prefs")
print(json.dumps(r.ref_id))
'''
    ids = {_json(r) for r in spawn_racers(reg, 5, pg_target.dsn)}
    assert len(ids) == 1
    assert store._read("SELECT COUNT(*) AS n FROM memory_references", ())[0]["n"] == 1


def test_a_bulk_confirmation_token_works_once_even_when_five_processes_try_together(pg_target):
    token = ForgettingStore(pg_target).issue_confirmation_token(tenant_id="t1", end_user_id="u1",
                                                                action_kind="erase_all", actor_id="owner")
    use = CHILD_HEAD + f'''
# --- GO ---
ok, why = ForgettingStore(target).consume_confirmation_token(raw_token={token.token!r}, tenant_id="t1",
                                                              end_user_id="u1", action_kind="erase_all", actor_id="owner")
print(json.dumps([ok, why]))
'''
    answers = [_json(r) for r in spawn_racers(use, 5, pg_target.dsn)]
    assert sorted(a[0] for a in answers) == [False] * 4 + [True]
    assert {a[1] for a in answers if not a[0]} == {"confirmation_token_already_used"}


def test_pause_windows_open_and_close_across_processes_and_two_pauses_make_one_window(pg_target):
    pause = CHILD_HEAD + '''
# --- GO ---
MemoryPauseTracker(target).record_pause("t1", "agent", datetime(2026, 12, 20, tzinfo=timezone.utc))
print(json.dumps(True))
'''
    assert all(_json(r) for r in spawn_racers(pause, 5, pg_target.dsn))
    tracker = MemoryPauseTracker(pg_target)
    assert len(tracker.list_windows("t1", "agent")) == 1            # not five
    at = datetime_utc(2026, 12, 21)
    assert tracker.is_in_off_period("t1", "agent", at)
    resume = CHILD_HEAD + '''
# --- GO ---
MemoryPauseTracker(target).record_resume("t1", "agent", datetime(2026, 12, 22, tzinfo=timezone.utc))
print(json.dumps(True))
'''
    assert _json(spawn_racers(resume, 1, pg_target.dsn)[0])
    assert tracker.is_in_off_period("t1", "agent", at)                  # said inside the window: still off
    assert not tracker.is_in_off_period("t1", "agent", datetime_utc(2026, 12, 23))   # after it: on again
    assert tracker.list_windows("t1", "agent")[0]["resumed_at"] is not None


def datetime_utc(*a):
    from datetime import datetime, timezone
    return datetime(*a, tzinfo=timezone.utc)


def test_markers_survive_a_restart_and_hold_hashes_never_the_forgotten_text(pg_target):
    secret = "My private medical diagnosis is XYZ-999"
    ForgettingStore(pg_target).create_marker(tenant_id="t1", end_user_id="u1", action_kind="forget_fact",
                                             content_hash=hash_content(secret), target_ref_hash=None,
                                             cutoff_at="2026-12-20T00:00:00+00:00")
    again = ForgettingStore(pg_target)                                   # "a new process": nothing kept in memory
    assert again.is_blocked("t1", "u1", source="queued_job", text=secret).blocked
    assert not again.is_blocked("t1", "u1", source="queued_job", text="something else").blocked
    dump = json.dumps([dict(r) for r in again._read("SELECT * FROM deletion_markers", ())])
    assert "XYZ-999" not in dump and hash_content(secret) in dump       # Postgres twin of the SQLite-dump test


# ---- row-level security on every table of this part -----------------------------------------------------------------
ROWS = {   # table -> (key column, insert statement taking tenant_id first, then a key)
    "deletion_markers": "INSERT INTO deletion_markers (tenant_id, marker_id, end_user_id, action_kind, cutoff_at, status, created_at) "
                        "VALUES (%s, %s, 'u', 'erase_all', 'c', 'pending', 'c')",
    "bulk_confirmation_tokens": "INSERT INTO bulk_confirmation_tokens (tenant_id, token_hash, end_user_id, action_kind, actor_id, expires_at) "
                                "VALUES (%s, %s, 'u', 'erase_all', 'o', 'e')",
    "sharing_grants": "INSERT INTO sharing_grants (tenant_id, grant_id, end_user_id, profile_id, source_agent_id, target_agent_id, "
                      "data_category, purpose, consent_scope, granted_by, granted_at) VALUES (%s, %s, 'u', 'p', 'a', 'b', 'd', 'r', 's', 'g', 't')",
    "memory_references": "INSERT INTO memory_references (tenant_id, ref_id, end_user_id, profile_id, source_agent_id, source_memory_id, "
                         "data_category, created_at) VALUES (%s, %s, 'u', 'p', 'a', %s, 'd', 't')",
    "memory_pause_windows": "INSERT INTO memory_pause_windows (tenant_id, agent_id, paused_at) VALUES (%s, %s, 't')",
}


def _as_runtime(dsn):
    conn = psycopg.connect(dsn, autocommit=True)
    conn.execute("SET search_path TO release_b")
    conn.execute("SET ROLE release_b_runtime")
    return conn


def _insert(conn, table, tenant, key):
    sql = ROWS[table]
    args = (tenant, key, key) if table == "memory_references" else (tenant, key)
    conn.execute(sql, args)


@pytest.mark.parametrize("table", sorted(ROWS))
def test_tenant_a_cannot_read_or_change_tenant_b_rows(pg_target, table):
    conn = _as_runtime(pg_target.dsn)
    conn.execute("SELECT set_config('app.scope', 'system', false)")
    _insert(conn, table, "A", "ka")
    _insert(conn, table, "B", "kb")
    conn.execute("SELECT set_config('app.scope', 'tenant', false), set_config('app.tenant_id', 'A', false)")
    assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 1
    assert conn.execute(f"SELECT count(*) FROM {table} WHERE tenant_id = 'B'").fetchone()[0] == 0
    assert conn.execute(f"DELETE FROM {table} WHERE tenant_id = 'B'").rowcount == 0
    assert conn.execute(f"UPDATE {table} SET tenant_id = tenant_id WHERE tenant_id = 'B'").rowcount == 0
    with pytest.raises(psycopg.errors.InsufficientPrivilege):             # writing a row into B's space is refused
        _insert(conn, table, "B", "kb2")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):             # and so is moving A's row to B
        conn.execute(f"UPDATE {table} SET tenant_id = 'B' WHERE tenant_id = 'A'")
    conn.execute("SELECT set_config('app.tenant_id', '', false)")         # no tenant named: nothing is visible
    assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    conn.execute("SELECT set_config('app.scope', 'system', false)")
    assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 2    # the rows are all still there
    conn.close()


def test_every_table_of_this_part_has_rls_on_and_nothing_granted_to_public(pg_cluster, pg_target):
    tables = ", ".join(f"'{t}'" for t in ROWS)
    out = pg_cluster.psql(pg_target.dsn.split("dbname=")[1].split()[0], "-c",
                          f"SELECT count(*) FILTER (WHERE c.relrowsecurity), count(*) FROM pg_class c "
                          f"WHERE c.relnamespace = 'release_b'::regnamespace AND c.relname IN ({tables})").strip()
    assert out == f"{len(ROWS)}|{len(ROWS)}"
    grants = pg_cluster.psql(pg_target.dsn.split("dbname=")[1].split()[0], "-c",
                             f"SELECT count(*) FROM information_schema.role_table_grants WHERE table_schema='release_b' "
                             f"AND table_name IN ({tables}) AND grantee IN ('PUBLIC', 'anon', 'authenticated', 'service_role')")
    assert grants.strip() == "0"
