"""Independent runtime checks. No network or model credentials."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import threading
from unittest.mock import MagicMock

import pytest
from tests.test_companion_engine import env  # noqa: F401 - isolated database and reply provider

from app.companion.memory_v3.mem0_native_runtime import (
    RuntimeIdentity, Mem0NativeRuntime, is_mem0_native_runtime_enabled,
)


def identity():
    return RuntimeIdentity("lab", "ten", "client", "user", "profile", "agent", "conv")


def test_disabled_flags_are_not_truthy_strings():
    for value in ("false", "0", 1, [], "yes"):
        assert not is_mem0_native_runtime_enabled(tenant_flags={"mem0_native_runtime_enabled": value})


def test_partition_keys_are_unambiguous():
    a = replace(identity(), client_id="part:mem0_native:client")
    b = replace(identity(), environment="lab:mem0_native:part")
    assert a.to_scope().namespace != b.to_scope().namespace


def test_concurrent_delivery_claims_one_write():
    runtime = Mem0NativeRuntime(MagicMock())
    started = threading.Event()
    release = threading.Event()

    def slow_write(*args, **kwargs):
        started.set()
        assert release.wait(3)
        return {"native_result": {"native_status": "ok"}}

    runtime.adapter.ingest_messages = MagicMock(side_effect=slow_write)
    def send():
        return runtime.ingest_messages(identity(), [{"role":"user", "content":"hello"}], message_id="m1")

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(send)
        assert started.wait(3)
        second = pool.submit(send)
        release.set()
        assert sorted([first.result()["deduplicated"], second.result()["deduplicated"]]) == [False, True]
    assert runtime.adapter.ingest_messages.call_count == 1


def test_engine_replay_bound_to_saved_turn(tmp_path, env, monkeypatch):
    import asyncio
    from app.companion import engine, store
    from app.companion.memory_v3.native_binding import bind_offline_session, for_conversation
    from app.companion.memory_v3.mem0_native_runtime import select_runtime_engine
    from app.companion.memory_v3.contracts import ScopeError
    from tests.test_companion_engine import reply
    from tests.test_mem0_native_runtime_3b import _make_fake_llm, _make_real_native_engine

    companion = next(row for row in env.db.rows("companions") if row["id"] == env.vastu["id"])
    companion["memory_level"] = 2
    person = asyncio.run(store.find_or_create_end_user("t1", "48213"))
    conv = asyncio.run(store.open_conversation("t1", companion["id"], person["id"], "calm"))
    llm, calls = _make_fake_llm({"filter coffee": ["User likes filter coffee"]})
    native = _make_real_native_engine(tmp_path, llm_fn=llm)
    try:
        session = select_runtime_engine("t1", companion, person["id"], conv["id"],
                                        flag_enabled=True, engine_factory=lambda _: native)
        monkeypatch.setattr(engine, "_provider", lambda *_: pytest.fail("unexpected fallback"))
        monkeypatch.setattr(engine, "_schedule_memory", lambda *_: pytest.fail("legacy refresh"))
        with bind_offline_session(session):
            with pytest.raises(ScopeError):
                for_conversation("other", companion, conv)
            assert reply(companion["id"], "I like filter coffee").status == "done"
            assert len(calls) == 1
            assert reply(companion["id"], "What drink do I like?").status == "done"
            assert "User likes filter coffee" in str(env.state["llm"][-1]["messages"])
            assert len(calls) == 2
        assert for_conversation("t1", companion, conv) is None
    finally:
        native.close()
