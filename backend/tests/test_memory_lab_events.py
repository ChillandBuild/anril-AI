from unittest.mock import Mock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.companion import memory_lab as lab
from app.dependencies.developer import get_developer
from app.routes.developer import router
from tests.unified_memory_fakes import message, scope


real_enqueue = lab._enqueue


@pytest.fixture
def rows(monkeypatch):
    monkeypatch.setenv("MEMORY_LAB_READERS", '{"t1":["dev"]}')
    monkeypatch.setenv("MEMORY_LAB_EVENTS", "1")
    monkeypatch.setenv("MEMORY_LAB_EVENT_KEY", "x" * 32)
    monkeypatch.setenv("MEMORY_LAB_TENANTS", '{"t1":"synthetic"}')
    events = []
    monkeypatch.setattr(lab, "_enqueue", events.append)
    return events


def test_developer_gate_and_cursor(monkeypatch, rows):
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    path = "/memory-lab/events?tenant_id=t1"
    def deny():
        raise HTTPException(403)
    app.dependency_overrides[get_developer] = deny
    assert client.get(path).status_code == 403
    app.dependency_overrides[get_developer] = lambda: {"user_id": "other"}
    assert client.get(path).status_code == 404
    app.dependency_overrides[get_developer] = lambda: {"user_id": "dev"}
    assert client.get(path + "&limit=201").status_code == 422
    assert client.get(path + "&after=-1").status_code == 422
    assert client.get(path.replace("t1", "t2")).status_code == 404
    monkeypatch.setattr(lab, "read_page", Mock(side_effect=Exception("private")))
    response = client.get(path)
    assert response.status_code == 503 and "private" not in response.text
    monkeypatch.setattr(lab, "read_page", lambda *args: {"events": []})
    assert client.get(path).headers["cache-control"] == "private, no-store"
    monkeypatch.delenv("MEMORY_LAB_EVENTS")
    assert client.get(path).status_code == 404


def test_native_events_do_not_include_payload_or_error(tmp_path, rows):
    from app.companion.memory_v3.mem0_native import Mem0NativeEngine, NativeEmbedderBridge
    from tests.test_mem0_native_runtime_3b import _fake_embed_768, _make_fake_llm
    writer, _ = _make_fake_llm({"coffee": ["User likes coffee"]})
    engine = Mem0NativeEngine(storage_dir=tmp_path / "native", llm_fn=writer,
                              embedder=NativeEmbedderBridge(_fake_embed_768))
    try:
        with lab.chat("t1", "owner-test:customer"):
            assert engine.add_messages(scope(), "I like coffee")["native_status"] == "ok"
            assert engine.search(scope(), "coffee")
            with pytest.raises(Exception):
                engine.search(scope(), "coffee", filters={"user_id": "other"})
        assert [(r["stage"], r["outcome"]) for r in rows] == [
            ("native_extraction", "passed"), ("storage", "passed"),
            ("native_search", "passed"), ("native_search", "failed")]
        assert "coffee" not in str(rows) and "customer" not in str(rows)
    finally:
        engine.close()


def test_connected_api_requires_separate_opt_in(rows):
    with lab.chat("t1", "real"):
        lab.emit(scope(), "ninai", "writer", "passed", configuration="unified")
    assert not rows


def test_metadata_contract_and_refusals(rows):
    with lab.chat("t1", "owner-test:FAKE_PRIVATE"):
        lab.emit(scope(), "ninai", "evidence_validation", "failed", configuration="unified",
                 message="FAKE_PRIVATE", memory="FAKE_PRIVATE", code="quote_not_in_source")
        lab.emit(scope(), "ninai", "writer", "passed", configuration="unified",
                 model="google/gemini-2.5-flash", tokens={"input": 5, "output": None, "cached": 0},
                 operation="a"*32+"-semantic")
    first, second = rows
    assert first["error"]["code"] == "quote_not_in_source"
    assert first["configurationVersion"] == "unified" and len(first["memoryId"]) == 32
    assert second["tokens"]["input"] == 5 and second["billingOperationId"].endswith("-semantic")
    assert "FAKE_PRIVATE" not in str(rows)
    for bad in (dict(prompt="private"), dict(error={"code":"bad", "message":"private"}),
                dict(tokens={"input": True}), dict(configurationVersion="other")):
        with pytest.raises(ValueError):
            lab._check_row({**first, **bad}, "t1")


def test_all_stages_roundtrip(rows):
    from pathlib import Path
    sql = (Path(__file__).parents[1]/"supabase/migrations_draft/DRAFT_memory_lab_events.sql").read_text()
    for engine, stages in lab._STAGES.items():
        for stage in stages:
            with lab.chat("t1", "owner-test:p"):
                lab.emit(scope(), engine, stage, "passed", configuration="unified" if engine == "ninai" else None)
            assert rows[-1]["stage"] == stage
            lab._check_row(rows[-1], "t1")
            assert f"'{stage}'" in sql
    assert all(f"'{key}'" in sql for key in lab.FIELDS)


def test_no_new_telemetry_when_disabled(monkeypatch, rows):
    monkeypatch.delenv("MEMORY_LAB_EVENTS")
    assert lab.erasure_enabled()  # Deletion must still work when collection is paused.
    with lab.chat("t1", "owner-test:xyz"):
        lab.emit(scope(), "ninai", "incoming_message", "passed")
    assert rows == []


def test_real_native_dedup_and_classification_metadata(tmp_path, rows):
    from app.companion.memory_v3.mem0_native_runtime import select_runtime_engine
    from tests.test_mem0_native_runtime_3b import _make_real_native_engine, _make_fake_llm
    writer, calls = _make_fake_llm({"coffee": ["User likes coffee"]})
    engine = _make_real_native_engine(tmp_path, llm_fn=writer)
    try:
        session = select_runtime_engine("t1", {"id":"agent","memory_level":2}, "u", "conv",
                                        flag_enabled=True, engine_factory=lambda _: engine,
                                        enable_classification=True)
        with lab.chat("t1", "owner-test:secret"):
            turns = [{"role":"user","content":"I like coffee"}]
            session.ingest(turns, message_id="m1")
            assert session.ingest(turns, message_id="m1")["deduplicated"]
        assert len(calls) == 1
        assert [r["stage"] for r in rows].count("exact_text_dedup") == 1
        assert any(r["stage"] == "advisory_classification" for r in rows)
        assert all(r.get("memoryId") for r in rows if r["stage"] == "storage")
        assert "secret" not in str(rows) and "coffee" not in str(rows)
    finally:
        engine.close()


def test_unknown_keys_and_untrusted_errors_not_exposed(rows, caplog):
    with lab.chat("t1", "owner-test:FAKE_PRIVATE"):
        lab.emit(scope(), "ninai", "writer", "failed", code="FAKE_PRIVATE",
                 configuration="unified", tokens={"input": "FAKE_PRIVATE"})
    assert "FAKE_PRIVATE" not in str(rows) + caplog.text


def test_usage_only_from_observed_provider_response(rows):
    with lab.chat("t1", "owner-test:x"):
        lab.bind_turn("t1", {"id":"a","memory_level":2,"memory_engine":"mem0_oss"}, {"id":"c"}, object())
        lab.note_usage("t1", "companion_reply", "gemini-3.5-flash-lite", {"total_input_tokens":42})
        lab.generated(True, 5)
    assert rows[0]["tokens"] == {"input":42, "output":None, "cached":None}
    assert rows[0]["modelId"] == "gemini-3.5-flash-lite"


def test_card_and_pilot_are_not_labelled_as_ninai(rows):
    for companion in ({"id":"a","memory_engine":"card"},
                      {"id":"a","memory_engine":"card_v2","memory_level":2,"_pilot":True}):
        with lab.chat("t1", "owner-test:abc"):
            lab.bind_turn("t1", companion, {"id":"c"}, None)
            lab.reply_event("incoming_message", "passed")
    assert not rows


# Ported from feat/ninai's Ninai-only versions (test_no_inferred_source_or_cross_tenant_and_broken_sink,
# test_slow_and_full_queue_does_not_block_chat) so the same Memory Lab guarantees hold for Mem0 Native.
def _mem0_session(tmp_path):
    from app.companion.memory_v3.mem0_native_runtime import select_runtime_engine
    from tests.test_mem0_native_runtime_3b import _make_real_native_engine, _make_fake_llm
    writer, calls = _make_fake_llm({"chennai": ["User lives in Chennai"]})
    engine = _make_real_native_engine(tmp_path, llm_fn=writer)
    session = select_runtime_engine("t1", {"id": "agent", "memory_level": 2}, "u", "conv",
                                    flag_enabled=True, engine_factory=lambda _: engine)
    return engine, session, calls


def test_mem0_no_inferred_source_or_cross_tenant_and_broken_sink(tmp_path, rows, monkeypatch):
    lab.emit(scope(), "mem0_oss", "native_extraction", "passed")   # no chat context: never recorded
    with lab.chat("t2", "real"):                                   # another tenant's chat: never recorded
        lab.emit(scope(), "mem0_oss", "native_extraction", "passed")
    assert not rows
    with lab.chat("t1", "owner-test:fake"):                        # control: the same event IS recorded here
        lab.emit(scope(), "mem0_oss", "native_extraction", "passed")
    assert [r["stage"] for r in rows] == ["native_extraction"]
    rows.clear()
    monkeypatch.setattr(lab, "_enqueue", Mock(side_effect=RuntimeError("private")))
    engine, session, calls = _mem0_session(tmp_path)
    try:
        with lab.chat("t1", "owner-test:fake"):                  # a broken Memory Lab sink never blocks the save
            session.ingest([{"role": "user", "content": "I live in Chennai"}], message_id="m")
        assert len(calls) == 1
    finally:
        engine.close()


def test_mem0_slow_and_full_queue_does_not_block_chat(tmp_path, monkeypatch, rows):
    import queue
    from threading import Event
    blocked, release = Event(), Event()

    def slow(row):
        blocked.set()
        release.wait(timeout=5)

    monkeypatch.setattr(lab, "write_event", slow)
    monkeypatch.setattr(lab, "_enqueue", real_enqueue)
    engine, session, calls = _mem0_session(tmp_path)
    try:
        with lab.chat("t1", "owner-test:test"):
            lab.emit(scope(), "mem0_oss", "native_extraction", "passed")
            assert blocked.wait(1)                               # the worker is stuck writing one event
            monkeypatch.setattr(lab._queue, "put_nowait", Mock(side_effect=queue.Full))
            session.ingest([{"role": "user", "content": "I live in Chennai"}], message_id="mid")
            assert len(calls) == 1                               # the save still ran with the queue full
    finally:
        release.set()
        lab._queue.join()
        engine.close()
