"""Release B's Mem0 storage in Postgres (part 60): memories as pgvector rows, Mem0's change history as rows.

Real PostgreSQL + pgvector on a throwaway cluster (the pg_cluster fixture), real Mem0 PGVector class (subclassed),
the real Mem0NativeEngine. Only the paid edge (writer, embedder) is a scripted fake, so this proves storage, tenant
isolation and erasure, not extraction quality.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

os.environ["MEM0_TELEMETRY"] = "false"   # before mem0 is first imported
os.environ.setdefault("MEM0_DIR", tempfile.mkdtemp(prefix="anril-mem0-test-"))
pytest.importorskip("mem0")
psycopg = pytest.importorskip("psycopg")

from app.companion import release_b_pg as pg
from app.companion.memory_v3 import mem0_postgres as m0
from app.companion.release_b_engines.contract import Exchange, Owner, WriterSelection
from app.companion.release_b_engines.mem0_engine import Mem0ReleaseBEngine
from tests.release_b_engine_fakes import FakeProviderCalls, embed_768
from tests.release_b_pg_support import spawn_racers

OWNER = Owner("tenant-a", "agent-a", "user-a", "conv-1")
OTHER = replace(OWNER, tenant_id="tenant-b", user_id="user-b")
WRITER = WriterSelection(mode="single", single_model_id="vendor/selected-writer")
NOW = datetime(2026, 3, 5, 10, 0, tzinfo=timezone.utc)
RUNTIME_TABLES = ("mem0_vectors", "mem0_vectors_entities", "mem0_history", "mem0_messages",
                  "mem0_user_sessions", "mem0_session_owners")


def scripted(messages, model_id, role):
    prompt = messages[-1]["content"].split("## New Messages")[-1].split("## Observation Date")[0]
    return json.dumps({"memory": [{"text": fact} for fact in re.findall(r"FACT\[([^\]]+)\]", prompt)]})


def calls_():
    return FakeProviderCalls(scripted)


def save(engine, owner, number, fact):
    exchange = Exchange(f"ex-{number}", f"FACT[{fact}]", "Noted.", NOW, "Asia/Kolkata", "2024-02-29")
    return engine.save_exchanges(owner, [exchange], writer=WRITER, calls=calls_())


def texts(engine, owner):
    return sorted(r.text for r in engine.list_records(owner))


@pytest.fixture
def engine(pg_target):
    engine = Mem0ReleaseBEngine.open_production(pg_target)
    yield engine
    engine.close()


def as_runtime(pg_target, tenant=None):
    """A raw connection exactly as the server's role sees it: not the owner, RLS on, optionally one tenant's scope."""
    conn = psycopg.connect(pg_target.dsn, autocommit=True)
    conn.execute(f"SET ROLE {pg_target.role}")
    conn.execute("SET search_path TO release_b, extensions, public")
    scope = "tenant" if tenant else "system"
    conn.execute("SELECT set_config('app.scope', %s, false), set_config('app.tenant_id', %s, false)", (scope, tenant or ""))
    return conn


def count(conn, table):
    return conn.execute(f"SELECT count(*) FROM release_b.{table}").fetchone()[0]


# ---- (1) vectors: add / search / update / delete through Mem0's own PGVector class ----------------------------

def test_vector_add_search_update_delete_round_trip(pg_target):
    db = pg.open_db(pg_target)
    store = m0.ReleaseBPGVector(collection_name=m0.MEMORY_TABLE, embedding_model_dims=768, db=db)
    texts_ = {"tea": "likes jasmine tea", "bike": "owns a red bike", "dog": "has a dog named Bruno"}
    ids = {name: str(uuid.uuid4()) for name in texts_}
    with m0.tenant_context("tenant-a"):
        store.insert([embed_768(t) for t in texts_.values()],
                     [{"data": t, "anril_tenant_id": "tenant-a", "user_id": "u", "agent_id": "a"} for t in texts_.values()],
                     list(ids.values()))
        hits = store.search("jasmine tea", embed_768("likes jasmine tea"), top_k=2)
        assert hits[0].id == ids["tea"] and hits[0].payload["data"] == "likes jasmine tea"
        assert store.get(ids["bike"]).payload["data"] == "owns a red bike"
        store.update(ids["bike"], vector=embed_768("owns a blue scooter"),
                     payload={"data": "owns a blue scooter", "anril_tenant_id": "tenant-a", "user_id": "u", "agent_id": "a"})
        assert store.get(ids["bike"]).payload["data"] == "owns a blue scooter"
        assert store.search("scooter", embed_768("owns a blue scooter"), top_k=1)[0].id == ids["bike"]
        assert store.count_matching({"user_id": "u"}) == 3
        store.delete(ids["dog"])
        assert store.get(ids["dog"]) is None and store.count_matching({"user_id": "u"}) == 2
        assert store.delete_matching({"user_id": "u"}) == 2 and store.count_matching({"user_id": "u"}) == 0


def test_pgvector_matches_local_qdrant_for_dense_search_and_crud(pg_target):
    from mem0.vector_stores.qdrant import Qdrant
    from qdrant_client import QdrantClient

    pg_store = m0.ReleaseBPGVector(collection_name=m0.MEMORY_TABLE, embedding_model_dims=768, db=pg.open_db(pg_target))
    client = QdrantClient(":memory:")
    q_store = Qdrant(collection_name="parity", embedding_model_dims=768, client=client)
    q_store._get_bm25_encoder = lambda: None  # Dense comparison; never download a model.
    facts = ["likes jasmine tea", "owns a red bike", "has a dog named Bruno", "எனக்கு தேநீர் பிடிக்கும்", "enakku coffee pidikkum"]
    ids = [str(uuid.uuid4()) for _ in facts]
    payloads = [{"data": fact, "anril_tenant_id": "tenant-a", "user_id": "u", "agent_id": "a"} for fact in facts]
    vectors = [embed_768(fact) for fact in facts]
    try:
        with m0.tenant_context("tenant-a"):
            for store in (pg_store, q_store):
                store.insert(vectors, payloads, ids)
            elapsed = [0.0, 0.0]
            for query in facts:
                results = []
                for i, store in enumerate((pg_store, q_store)):
                    start = time.perf_counter()
                    results.append(store.search(query, embed_768(query), top_k=3, filters={"user_id": "u"}))
                    elapsed[i] += time.perf_counter() - start
                assert [r.id for r in results[0]] == [r.id for r in results[1]]
                assert [r.score for r in results[0]] == pytest.approx([r.score for r in results[1]], abs=1e-5)
                assert all(not store.search(query, embed_768(query), filters={"user_id": "other"})
                           for store in (pg_store, q_store))
            updated = {**payloads[1], "data": "owns a blue scooter"}
            for store in (pg_store, q_store):
                store.update(ids[1], vector=embed_768(updated["data"]), payload=updated)
                assert store.get(ids[1]).payload["data"] == updated["data"]
                store.delete(ids[2])
                assert store.get(ids[2]) is None
            print(f"five local searches: pgvector={elapsed[0]:.4f}s qdrant={elapsed[1]:.4f}s")
    finally:
        client.close()


def test_a_vector_row_without_a_tenant_or_for_another_tenant_is_refused(pg_target):
    db = pg.open_db(pg_target)
    store = m0.ReleaseBPGVector(collection_name=m0.MEMORY_TABLE, embedding_model_dims=768, db=db)
    with pytest.raises(PermissionError):
        store.insert([embed_768("x")], [{"data": "x"}], [str(uuid.uuid4())])      # no tenant in scope, none in payload
    with m0.tenant_context("tenant-a"), pytest.raises(PermissionError):
        store.insert([embed_768("x")], [{"data": "x", "anril_tenant_id": "tenant-b"}], [str(uuid.uuid4())])
    assert m0.exists_in_any_scope(store, str(uuid.uuid4())) is False


def test_the_embedding_contract_is_checked_against_the_database(pg_target):
    db = pg.open_db(pg_target)
    m0.verify_store_meta(db, model="gemini-embedding-2", dims=768)
    with pytest.raises(ValueError, match="mismatch"):
        m0.verify_store_meta(db, model="gemini-embedding-2", dims=1536)


def test_vector_search_has_no_approximate_index(pg_target):
    store = m0.ReleaseBPGVector(collection_name=m0.MEMORY_TABLE, embedding_model_dims=768, db=pg.open_db(pg_target))
    assert not store.use_hnsw and not store.use_diskann
    with as_runtime(pg_target) as conn:
        indexes = conn.execute("SELECT indexdef FROM pg_indexes WHERE schemaname = 'release_b' "
                               "AND tablename IN ('mem0_vectors', 'mem0_vectors_entities')").fetchall()
    assert all('using hnsw' not in row[0].lower() and 'using ivfflat' not in row[0].lower() for row in indexes)


# ---- (2) tenant isolation on the real database, as the runtime role ---------------------------------------------

def test_tenant_isolation_of_vector_entity_history_and_message_rows(engine, pg_target):
    mine = save(engine, OWNER, 1, "Likes jasmine tea").stored_ids
    theirs = save(engine, OTHER, 2, "Lives in Madurai").stored_ids
    assert mine and theirs
    # Mem0's name index only fills when spaCy is installed (not offline), so write two of its rows the way Mem0 does:
    # no tenant in the payload; the tenant of the call is stamped on.
    names = m0.ReleaseBPGVector(collection_name=m0.ENTITY_TABLE, embedding_model_dims=768, db=pg.open_db(pg_target))
    for tenant, name in (("tenant-a", "Bruno"), ("tenant-b", "Madurai")):
        with m0.tenant_context(tenant):
            names.insert([embed_768(name)], [{"data": name, "entity_type": "PROPER", "user_id": "u", "agent_id": "a"}],
                         [str(uuid.uuid4())])
    as_a, as_b = as_runtime(pg_target, "tenant-a"), as_runtime(pg_target, "tenant-b")
    everything = as_runtime(pg_target)                 # system scope: the server's own default, sees all
    seen = {}
    for table in RUNTIME_TABLES:
        total = count(everything, table)
        a, b = count(as_a, table), count(as_b, table)
        seen[table] = (a, b, total)
        assert total > 0 and a > 0 and b > 0 and a + b == total, (table, seen[table])
    for conn, tenant in ((as_a, "tenant-a"), (as_b, "tenant-b")):
        for table in ("mem0_vectors", "mem0_vectors_entities", "mem0_history", "mem0_messages"):
            assert {r[0] for r in conn.execute(f"SELECT tenant_id FROM release_b.{table}")} == {tenant}
    assert {r[0] for r in as_a.execute("SELECT id::text FROM release_b.mem0_vectors")} == set(mine)
    # a tenant cannot write, update or delete another tenant's rows, nor read them by id
    with pytest.raises(psycopg.Error):
        as_a.execute("INSERT INTO release_b.mem0_history (id, tenant_id, memory_id, event) VALUES ('x', 'tenant-b', 'm', 'ADD')")
    assert as_a.execute("DELETE FROM release_b.mem0_vectors WHERE id = %s::uuid", (theirs[0],)).rowcount == 0
    assert as_a.execute("UPDATE release_b.mem0_history SET new_memory = 'x' WHERE tenant_id = 'tenant-b'").rowcount == 0
    assert as_a.execute("SELECT count(*) FROM release_b.mem0_vectors WHERE id = %s::uuid", (theirs[0],)).fetchone()[0] == 0
    with pytest.raises(psycopg.Error):
        as_a.execute("INSERT INTO release_b.mem0_vectors (id, vector, payload) VALUES (gen_random_uuid(), NULL, "
                     "'{\"anril_tenant_id\": \"tenant-b\"}')")
    # and through the engine: tenant-a's call cannot read, list or forget tenant-b's memory
    assert texts(engine, OWNER) == ["Likes jasmine tea"] and texts(engine, OTHER) == ["Lives in Madurai"]
    assert not engine.forget_one(OWNER, theirs[0]) and not engine.verify_absent(OWNER, theirs)
    for conn in (as_a, as_b, everything):
        conn.close()


def _shared_name_rows(engine):
    """Two tenants, the SAME user id, agent id and name, so only the database rule can tell their rows apart."""
    memory, linked = engine._runtime.engine._memory, {}
    for tenant in ("tenant-a", "tenant-b"):
        linked[tenant] = str(uuid.uuid4())
        with m0.tenant_context(tenant):
            memory.entity_store.insert(
                [embed_768("Bruno")], [{"data": "Bruno", "entity_type": "PROPER", "user_id": "u", "agent_id": "a",
                                       "linked_memory_ids": [linked[tenant]]}], [str(uuid.uuid4())])
    return memory, linked


def test_mem0_threaded_name_search_stays_in_the_callers_tenant(engine, monkeypatch):
    memory, linked = _shared_name_rows(engine)
    monkeypatch.setattr(memory.embedding_model, "embed_batch", lambda texts, _action=None: [embed_768(t) for t in texts])
    threads, real = [], m0.ReleaseBPGVector.search

    def spy(self, *args, **kwargs):
        threads.append(threading.current_thread() is threading.main_thread())
        return real(self, *args, **kwargs)
    monkeypatch.setattr(m0.ReleaseBPGVector, "search", spy)
    for tenant in ("tenant-a", "tenant-b"):
        with m0.tenant_context(tenant):
            boosts = memory._compute_entity_boosts([("PROPER", "Bruno")], {"user_id": "u", "agent_id": "a"})
        assert set(boosts) == {linked[tenant]} and boosts[linked[tenant]] > 0      # its own boost, and only its own
    assert threads == [False, False]          # Mem0 really searched on its worker threads


def test_two_tenants_searching_names_at_once_never_mix(engine, monkeypatch):
    memory, linked = _shared_name_rows(engine)
    monkeypatch.setattr(memory.embedding_model, "embed_batch", lambda texts, _action=None: [embed_768(t) for t in texts])

    def ask(tenant):
        with m0.tenant_context(tenant):
            return tenant, set(memory._compute_entity_boosts([("PROPER", "Bruno")], {"user_id": "u", "agent_id": "a"}))
    with ThreadPoolExecutor(8) as pool:
        for tenant, found in pool.map(ask, ["tenant-a", "tenant-b"] * 20):
            assert found == {linked[tenant]}


def test_a_call_with_no_tenant_is_refused_not_given_every_tenant(engine, pg_target):
    memory, _linked = _shared_name_rows(engine)
    stored = save(engine, OWNER, 1, "Likes jasmine tea").stored_ids[0]
    for store in (memory.vector_store, memory.entity_store):
        for call in (lambda: store.search("Bruno", embed_768("Bruno")), lambda: store.get(stored),
                     lambda: store.list(), lambda: store.scroll({"user_id": "u"}, 10),
                     lambda: store.count_matching({"user_id": "u"}), lambda: store.delete(stored),
                     lambda: store.delete_matching({"user_id": "u"})):
            with pytest.raises(PermissionError, match="tenant"):
                call()
    for blank in (None, "", "  "):
        with pytest.raises(PermissionError), m0.tenant_context(blank):
            pass
    assert m0.exists_in_any_scope(memory.vector_store, stored) is True      # the one deliberate all-tenant check
    with pytest.raises(PermissionError):                                    # and it does not leave the door open
        memory.vector_store.get(stored)


def test_the_runtime_role_cannot_create_tables_so_mem0_never_tries(pg_target):
    conn = as_runtime(pg_target)
    for statement in ("CREATE TABLE release_b.sneaky (id int)", "CREATE TABLE public.sneaky (id int)",
                      "CREATE INDEX sneaky_idx ON release_b.mem0_vectors (id)",
                      "DROP TABLE release_b.mem0_vectors"):
        with pytest.raises(psycopg.Error):
            conn.execute(statement)
    conn.close()
    db = pg.open_db(pg_target)
    store = m0.ReleaseBPGVector(collection_name=m0.MEMORY_TABLE, embedding_model_dims=768, db=db)
    store._ensure_collection()                                # finds the migrated table, creates nothing
    for refused in (store.create_col, store.delete_col, store.reset):
        with pytest.raises(RuntimeError):
            refused()
    assert "mem0_vectors" in store.list_cols()
    with pytest.raises(ValueError):
        m0.ReleaseBPGVector(collection_name="somewhere_else", embedding_model_dims=768, db=db)


# ---- (3) change history and erasure -----------------------------------------------------------------------------

def plaintext_rows(conn, needle):
    like = f"%{needle}%"
    return (conn.execute("SELECT count(*) FROM release_b.mem0_history WHERE new_memory LIKE %s OR old_memory LIKE %s",
                         (like, like)).fetchone()[0],
            conn.execute("SELECT count(*) FROM release_b.mem0_messages WHERE content LIKE %s", (like,)).fetchone()[0],
            conn.execute("SELECT count(*) FROM release_b.mem0_vectors WHERE payload::text LIKE %s", (like,)).fetchone()[0])


def test_mem0_history_is_kept_in_postgres_and_read_back(engine, pg_target):
    stored = save(engine, OWNER, 1, "Likes jasmine tea").stored_ids[0]
    history = engine._runtime.engine.history(OWNER_SCOPE(engine), stored)
    assert [(h["event"], h["new_memory"]) for h in history] == [("ADD", "Likes jasmine tea")]
    assert history[0]["is_deleted"] is False and history[0]["memory_id"] == stored
    everything = as_runtime(pg_target)
    assert everything.execute("SELECT count(*) FROM release_b.mem0_history WHERE memory_id = %s", (stored,)).fetchone()[0] == 1
    everything.close()


def test_expired_memory_is_excluded_from_postgres_listing(engine, pg_target):
    expired = save(engine, OWNER, 20, "Old appointment").stored_ids[0]
    save(engine, OWNER, 21, "Current appointment")
    with as_runtime(pg_target, "tenant-a") as conn:
        conn.execute("UPDATE release_b.mem0_vectors SET payload = jsonb_set(payload, '{expiration_date}', "
                     "'\"2000-01-01\"'::jsonb) WHERE id = %s::uuid", (expired,))
    assert texts(engine, OWNER) == ["Current appointment"]


def test_exchange_that_saves_nothing_leaves_no_text_and_keeps_earlier_context(engine, pg_target):
    """Mem0 reads the last ten messages as context. One failed or empty exchange must not cost the person that
    context, and its own raw text must never reach the table."""
    def window():
        with as_runtime(pg_target, "tenant-a") as conn:
            return [r[0] for r in conn.execute("SELECT content FROM release_b.mem0_messages ORDER BY seq")]

    def failing(answer):
        exchange = Exchange(f"ex-{uuid.uuid4()}", "SECRETTEXT", "Noted.", NOW, "Asia/Kolkata", "2024-02-29")
        return engine.save_exchanges(OWNER, [exchange], writer=WRITER, calls=FakeProviderCalls(answer))

    for number in range(6):                                      # 12 lines: the ten-line window is full
        save(engine, OWNER, number, f"Fact number {number}")
    before = window()
    assert len(before) == 10 and "FACT[Fact number 5]" in before
    assert failing(lambda *_: '{"memory": []}').status == "nothing_to_store"
    assert window() == before
    assert failing(lambda *_: "not json at all").status not in ("stored", "nothing_to_store")
    assert window() == before
    assert plaintext_rows(as_runtime(pg_target), "SECRETTEXT") == (0, 0, 0)
    save(engine, OWNER, 7, "Newest fact")
    assert len(window()) == 10 and "FACT[Newest fact]" in window()


def OWNER_SCOPE(engine, owner=OWNER):
    return engine._identity(owner).to_scope()


def test_history_manager_keeps_mem0s_interface_and_the_last_ten_messages(pg_target):
    db = pg.open_db(pg_target)
    manager = m0.PgHistoryManager(db)
    with pytest.raises(PermissionError):                         # no tenant in scope: refuse, never guess one
        manager.add_history("m1", None, "text", "ADD")
    with m0.tenant_context("tenant-a"):
        manager.add_history("m1", None, "first", "ADD", created_at="2026-01-01T00:00:00", updated_at=None)
        manager.add_history("m1", "first", "second", "UPDATE", created_at="2026-01-01T00:00:00",
                            updated_at="2026-01-02T00:00:00", actor_id="u", role="user")
        manager.batch_add_history([{"memory_id": "m1", "old_memory": "second", "new_memory": None, "event": "DELETE",
                                    "created_at": "2026-01-01T00:00:00", "updated_at": "2026-01-03T00:00:00",
                                    "is_deleted": 1}])
        got = manager.get_history("m1")
        assert [h["event"] for h in got] == ["ADD", "UPDATE", "DELETE"]
        assert [h["is_deleted"] for h in got] == [False, False, True] and got[1]["actor_id"] == "u"
        manager.save_messages([{"role": "user", "content": f"line {n}"} for n in range(14)], "scope-1")
        last = manager.get_last_messages("scope-1")
        assert [m["content"] for m in last] == [f"line {n}" for n in range(4, 14)]
        assert [m["content"] for m in manager.get_last_messages("scope-1", limit=3)] == ["line 11", "line 12", "line 13"]
    with m0.tenant_context("tenant-b"):
        assert manager.get_history("m1") == [] and manager.get_last_messages("scope-1") == []
        with pytest.raises(RuntimeError):
            manager.reset()
    manager.close()


def test_hard_delete_scrubs_history_and_message_plaintext(engine, pg_target):
    keep = save(engine, OWNER, 1, "Collects stamps").stored_ids[0]
    gone = save(engine, OWNER, 2, "Allergic to peanuts").stored_ids[0]
    other = save(engine, OTHER, 3, "Allergic to peanuts too").stored_ids[0]
    everything = as_runtime(pg_target)
    assert plaintext_rows(everything, "peanuts")[0] >= 2 and plaintext_rows(everything, "peanuts")[1] >= 1
    assert engine.forget_one(OWNER, gone) and engine.verify_absent(OWNER, [gone])
    history_rows = everything.execute("SELECT count(*) FROM release_b.mem0_history WHERE memory_id = %s", (gone,)).fetchone()[0]
    assert history_rows == 0                                    # the history rows of the deleted memory are removed
    assert everything.execute("SELECT count(*) FROM release_b.mem0_history WHERE memory_id = %s", (keep,)).fetchone()[0] == 1
    assert everything.execute("SELECT count(*) FROM release_b.mem0_history WHERE memory_id = %s", (other,)).fetchone()[0] == 1
    tenant_a = as_runtime(pg_target, "tenant-a")
    assert plaintext_rows(tenant_a, "Allergic to peanuts") == (0, 0, 0)
    assert engine.forget_all(OWNER) == 1
    assert plaintext_rows(everything, "stamps") == (0, 0, 0)
    assert plaintext_rows(tenant_a, "Allergic to peanuts") == (0, 0, 0)
    # the other tenant's history and messages are untouched, and the removed owner's session rows are gone
    assert texts(engine, OTHER) == ["Allergic to peanuts too"]
    assert everything.execute("SELECT count(*) FROM release_b.mem0_history WHERE memory_id = %s", (other,)).fetchone()[0] == 1
    assert everything.execute("SELECT count(*) FROM release_b.mem0_session_owners WHERE tenant_id = 'tenant-a'").fetchone()[0] == 0
    assert everything.execute("SELECT count(*) FROM release_b.mem0_messages WHERE tenant_id = 'tenant-a'").fetchone()[0] == 0
    tenant_a.close()
    everything.close()
