"""Failures that must be visible, lookups that must not queue, and deletion that must be complete."""
import sqlite3
import threading
import time

import pytest

from app.companion.memory_v3.contracts import Scope
from tests.test_mem0_native_runtime_3b import _fake_embed_768, _make_fake_llm, _make_real_native_engine


def scope(tenant="t1", user="u1", agent="a1"):
    return Scope(namespace="offline:c", tenant_id=tenant, user_id=user, profile_id=user, agent_id=agent)


def turn(text):
    return [{"role": "user", "content": text}]


def raw(engine, table="messages"):
    with sqlite3.connect(engine.history_db_path) as db:
        return db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_failed_memory_embedding_is_an_error_and_is_not_repeated(tmp_path):
    tries = []

    def embed(text, *args, **kwargs):
        if "filter coffee" in text and "User likes" in text:
            tries.append(text)
            raise RuntimeError("provider down")
        return _fake_embed_768(text, *args)

    llm, _ = _make_fake_llm({"filter coffee": ["User likes filter coffee"]})
    engine = _make_real_native_engine(tmp_path, llm_fn=llm, embed_fn=embed)
    try:
        got = engine.add_messages(scope(), turn("I like filter coffee"))
        assert got["native_status"] == "error"       # never "no_memory": a memory was lost
        assert len(tries) == 1                        # an unknown charge is not silently repeated
        assert engine.get_all(scope()) == []
        assert raw(engine) == 0
    finally:
        engine.close()


def test_search_does_not_wait_for_another_persons_write_on_a_server_store(tmp_path):
    started, release = threading.Event(), threading.Event()

    def slow(messages):
        started.set()
        assert release.wait(5)
        return '{"memory": []}'

    engine = _make_real_native_engine(tmp_path, llm_fn=slow)
    engine.concurrent_search = True   # what a dedicated Qdrant server sets; the embedded store is not thread-safe
    engine._memory.search = lambda *a, **k: {"results": []}
    writer = threading.Thread(target=lambda: engine.add_messages(scope("t1"), turn("hello there")))
    writer.start()
    try:
        assert started.wait(5)
        begin = time.monotonic()
        assert engine.search(scope("t2"), "anything") == []
        assert time.monotonic() - begin < 1
    finally:
        release.set()
        writer.join()
        engine.close()


def test_embedded_store_still_takes_one_operation_at_a_time(tmp_path):
    engine = _make_real_native_engine(tmp_path, llm_fn=lambda m: '{"memory": []}')
    assert engine.concurrent_search is False
    engine.close()


def test_a_lookup_during_a_write_keeps_each_persons_own_scope(tmp_path):
    seen, started, release = [], threading.Event(), threading.Event()

    def slow(messages):
        started.set()
        assert release.wait(5)
        return '{"memory": [{"text": "User likes tea"}]}'

    engine = _make_real_native_engine(tmp_path, llm_fn=slow)
    engine.concurrent_search = True
    original = engine.embedder.embed
    engine.embedder.embed = lambda text, action=None, *, scope=None: (
        seen.append((text, scope.tenant_id)), original(text, action, scope=scope))[1]
    engine._memory.search = lambda q, **k: (engine._memory.embedding_model.embed(q, "search"), {"results": []})[1]
    out = {}
    writer = threading.Thread(target=lambda: out.update(engine.add_messages(scope("t1"), turn("I like tea"))))
    writer.start()
    try:
        assert started.wait(5)
        engine.search(scope("t2"), "B question")
    finally:
        release.set()
        writer.join()
    assert out["native_status"] == "ok" and out["embed_calls"] == 2
    assert ("B question", "t2") in seen
    assert {tenant for text, tenant in seen if text != "B question"} == {"t1"}
    engine.close()


def entity(engine, who, text):
    """What Mem0 writes when its optional language pack finds a name."""
    from app.companion.memory_v3.mem0_native import _mem0_user_key
    import uuid

    engine._memory.entity_store.insert(
        vectors=[_fake_embed_768(text, "RETRIEVAL_DOCUMENT")], ids=[str(uuid.uuid4())],
        payloads=[{"data": text, "user_id": _mem0_user_key(who), "agent_id": who.agent_id, "linked_memory_ids": []}])


def entities(engine):
    rows = engine._memory.entity_store.list(top_k=100)
    rows = rows[0] if rows and isinstance(rows[0], list) else rows
    return sorted(row.payload["data"] for row in rows)


def test_names_are_deleted_even_after_a_restart(tmp_path):
    llm, _ = _make_fake_llm({"Priya": ["User's sister is Priya"], "Ravi": ["User's boss is Ravi"]})
    engine = _make_real_native_engine(tmp_path, llm_fn=llm)
    engine.add_messages(scope(user="u1"), turn("Priya is my sister"))
    engine.add_messages(scope(user="u2"), turn("Ravi is my boss"))
    entity(engine, scope(user="u1"), "Priya")
    entity(engine, scope(user="u2"), "Ravi")
    engine.close()
    engine = _make_real_native_engine(tmp_path, llm_fn=llm)
    try:
        engine.delete_scope(scope(user="u1"), user_level=True)
        assert entities(engine) == ["Ravi"]
    finally:
        engine.close()


@pytest.mark.parametrize("target, left", [
    (dict(agent_id="a1"), {("t1", "u1", "a2"), ("t2", "u1", "a1")}),
    (dict(), {("t2", "u1", "a1")}),
])
def test_agent_and_tenant_deletion_stay_inside_their_line(tmp_path, target, left):
    llm, _ = _make_fake_llm({"tea": ["User likes tea"]})
    engine = _make_real_native_engine(tmp_path, llm_fn=llm)
    everyone = [("t1", "u1", "a1"), ("t1", "u2", "a1"), ("t1", "u1", "a2"), ("t2", "u1", "a1")]
    try:
        for who in everyone:
            assert engine.add_messages(scope(*who), turn("I like tea"))["native_status"] == "ok"
            entity(engine, scope(*who), "-".join(who))
        done = engine.delete_partition(namespace="offline:c", tenant_id="t1", **target)
        assert done["deleted_count"] == len(everyone) - len(left)
        assert {who for who in everyone if engine.get_all(scope(*who))} == left
        assert entities(engine) == sorted("-".join(who) for who in left)
        assert raw(engine) == len(left) and raw(engine, "history") == len(left)
    finally:
        engine.close()


def test_partition_deletion_refuses_a_missing_tenant(tmp_path):
    engine = _make_real_native_engine(tmp_path, llm_fn=lambda m: '{"memory": []}')
    try:
        with pytest.raises(ValueError):
            engine.delete_partition(namespace="offline:c", tenant_id="")
    finally:
        engine.close()


def test_a_memory_the_store_refused_is_never_reported_as_a_clean_save(tmp_path):
    llm, _ = _make_fake_llm({"filter coffee": ["User likes filter coffee", "User lives in Hosur"]})
    engine = _make_real_native_engine(tmp_path, llm_fn=llm)
    store = engine._memory.vector_store.client
    real = store.upsert

    def upsert(collection_name, points, **kwargs):
        if any("Hosur" in p.payload.get("data", "") for p in points):
            raise RuntimeError("disk full")
        return real(collection_name=collection_name, points=points, **kwargs)

    store.upsert = upsert
    try:
        got = engine.add_messages(scope(), turn("I like filter coffee"))
        assert got["native_status"] == "partial"
        assert [r["memory"] for r in got["results"]] == ["User likes filter coffee"]
        store.upsert = real
        assert engine.add_messages(scope(), turn("I like filter coffee"))["native_status"] == "ok"
        assert len(engine.get_all(scope())) == 2     # a later retry adds only the missing one
    finally:
        engine.close()
