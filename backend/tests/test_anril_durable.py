import socket
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from app.companion.memory_v3.contracts import Scope
from app.companion.memory_v3.durable import DurableStore, PermanentWriteError

S = Scope("t", "u", "p", "a")


def turns(i, text="tea", ts=None):
    return [
        {
            "id": str(i),
            "role": "user",
            "content": text,
            "ts": ts or datetime.now(UTC).isoformat(),
        }
    ]


def embed(text, kind):
    assert kind in {"document", "query"}
    return ([1.0, 0.0] if text == "tea" else [0.0, 1.0]) + [0.0] * 766


def writer(scope, messages, existing):
    return [
        {
            "fact": messages[-1]["content"],
            "status": "confirmed",
            "source_message_ids": [messages[-1]["id"]],
            "reason_status": "unknown",
            "reason": None,
        }
    ]


def test_durable_real_mem0(tmp_path, monkeypatch):
    pytest.importorskip("mem0.vector_stores.qdrant")
    monkeypatch.setattr(socket.socket, "connect", lambda *_: pytest.fail("network"))
    s = DurableStore(tmp_path, embed)
    assert s.enqueue(S, turns(1))
    assert not s.enqueue(S, turns(1))
    assert s.enqueue(S, turns(2, "milk"))
    assert len(s.pending(S)) == 2
    assert s.process_one(writer)
    assert s.process_one(writer)
    assert not s.process_one(writer)
    assert not s.enqueue(S, turns(1))
    s.close()
    s = DurableStore(tmp_path, embed)
    assert s.search(S, "tea", limit=1)[0]["fact"] == "tea"
    assert s.search(S, "milk", limit=1)[0]["fact"] == "milk"
    for field in ["agent_id", "tenant_id", "user_id", "namespace", "profile_id"]:
        other = replace(S, **{field: "x"})
        assert not s.search(other, "tea")
        assert not s.export(other)
    assert s.export_user("t", "u")[0]["agent_id"] == "a"


def test_erase_race(tmp_path):
    s = DurableStore(tmp_path, embed)
    old = turns(1)
    s.enqueue(S, old)

    def deleting(scope, m, e):
        DurableStore(tmp_path, embed).forget_user("t", "u")
        return writer(scope, m, e)

    s.process_one(deleting)
    assert not s.export(S)
    assert not s.enqueue(S, old)
    assert s.enqueue(S, old + turns(2, "milk"))

    def check(scope, m, e):
        assert len(m) == 1 and m[0]["content"] == "milk"
        return writer(scope, m, e)

    s.process_one(check)


def test_conflict_correction_forget(tmp_path):
    s = DurableStore(tmp_path, embed)
    s.enqueue(S, turns(1))
    s.process_one(writer)
    s.enqueue(S, turns(2, "milk"))
    s.process_one(
        lambda a, b, e: [
            dict(writer(a, b, e)[0], status="conflicting", conflicts_with=[e[0]["id"]])
        ]
    )
    assert [v["status"] for v in s.export(S)] == ["conflicting"] * 2
    s.enqueue(S, turns(3, "coffee"))
    s.process_one(
        lambda a, b, e: [dict(writer(a, b, e)[0], supersedes=[x["id"] for x in e])]
    )
    assert [v["status"] for v in s.export(S)] == ["superseded"] * 2 + ["confirmed"]
    s.forget(S, [s.export(S)[-1]["id"]])
    assert not s.search(S, "tea")
    s.forget(S)
    assert not s.export(S)


def test_crash_parks_stale_lease_and_retries_known_failure(tmp_path):
    t = [100]
    s = DurableStore(tmp_path, embed, clock=lambda: t[0], lease_seconds=20)
    s.enqueue(S, turns(1))
    s.enqueue(S, turns(2, "second"))
    assert s._claim()
    assert not s.process_one(writer)
    t[0] += 21
    assert s.process_one(writer)
    assert [r["fact"] for r in s.export(S)] == ["second"]

    def invalid(*args):
        raise ValueError("malformed output")

    s.enqueue(S, turns(3))
    for delay in [1, 2, 4]:
        with pytest.raises(ValueError):
            s.process_one(invalid)
        assert not s.process_one(writer)
        t[0] += delay
    assert not s.process_one(writer)
    s.enqueue(S, turns(4))
    with pytest.raises(PermanentWriteError):
        s.process_one(lambda *_: (_ for _ in ()).throw(PermanentWriteError()))
    t[0] += 1000
    assert not s.process_one(writer)


def test_agent_erase_and_partial_cutoff(tmp_path):
    s = DurableStore(tmp_path, embed)
    other = replace(S, agent_id="other")
    tenant = replace(S, tenant_id="other")
    before = turns(2, "late")
    for scope in (S, other, tenant):
        s.enqueue(scope, turns(1))
        s.process_one(writer)
    s.forget(S, [s.export(other)[0]["id"]])
    assert len(s.export(S)) == 1
    s.forget(S, s.export(S)[0]["id"])
    assert not s.enqueue(S, before)
    assert not s.export(S)
    assert len(s.export(other)) == 1
    s.enqueue(other, turns(3))
    s.forget_agent("t", "other")
    assert not s.pending(other) and not s.export(other)
    assert s.cutoff(other) and not s.enqueue(other, before)
    assert s.export(tenant) and not s.cutoff(tenant)


def test_vector_erase_race(tmp_path):
    s = DurableStore(tmp_path, embed)
    s.enqueue(S, turns(1))
    s.process_one(writer)

    def deleting(text, kind):
        s.forget(S)
        return embed(text, kind)

    assert not DurableStore(tmp_path, deleting).search(S, "tea")
    assert b'"tea"' not in s.path.read_bytes()


def test_empty_delete_fences_pending_preserves_facts(tmp_path):
    s = DurableStore(tmp_path, embed)
    s.enqueue(S, turns(1))
    s.process_one(writer)
    late = turns(3)
    s.enqueue(S, turns(2))
    s.forget(S, [])
    assert not s.pending(S) and not s.enqueue(S, late)
    assert len(s.export(S)) == 1


def test_native_mem0_search_single_query(tmp_path, monkeypatch):
    pytest.importorskip("mem0")
    from mem0.memory.main import Memory

    calls = []
    real = Memory.search

    def track(self, *args, **kwargs):
        calls.append("search")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Memory, "search", track)

    def embedding(text, kind):
        calls.append(kind)
        return embed(text, kind)

    s = DurableStore(tmp_path, embedding)
    s.enqueue(S, turns(1))
    s.process_one(writer)
    assert s.search(S, "tea")[0]["fact"] == "tea"
    assert calls == ["document", "query", "search"]
    assert {p.name for p in tmp_path.iterdir()} == {"memory.sqlite3"}


def test_delayed_reason_updates_one_source_and_erases_lineage(tmp_path):
    s = DurableStore(tmp_path, embed)
    s.enqueue(S, turns(1))
    s.process_one(writer)
    (first,) = s.export(S)
    s.enqueue(S, turns(1) + turns(2, "tea because it is warm"))
    s.process_one(
        lambda *args: [
            dict(
                first,
                reason="it is warm",
                reason_status="confirmed",
                reason_evidence_ids=["2"],
            )
        ]
    )
    (enriched,) = s.export(S)
    assert enriched["id"] == first["id"] and enriched["reason"] == "it is warm"
    s.enqueue(S, turns(3, "tea was wrong. Coffee"))
    s.process_one(lambda a, b, c: [dict(writer(a, b, c)[0], supersedes=[first["id"]])])
    s.forget(S, [first["id"]])
    assert s.export(S) == []
