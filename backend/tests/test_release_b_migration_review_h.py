"""Sixth review round (24 Dec), including deletion races and search catch-up regressions."""
import asyncio
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from app.companion import memory_card, memory_embed, memory_search, memory_sweep, store
from app.companion.release_b_engines.contract import Owner
from tests.test_release_b_jothidar_migration_e2e import (  # noqa: F401
    A, BASE, PICKED, T, _engine_of, _mem0, _prepare_and_approve, _probes, _seed_jothidar, env, world)
from tests.test_release_b_migration_review_c import _drain, _go, _learn, _mark, _mem0_count, _pending, _runner
from tests.test_release_b_migration_review_f import _memory_off, _unlearned, _msg
from tests.test_release_b_migration_review_g import _cut_chat, _last


def _later():
    return datetime.now(timezone.utc) + timedelta(hours=1)


def _fake_index(monkeypatch):
    chunks = []

    async def embed(texts, *a, **k):
        return [None] * len(texts)

    async def upsert(rows):
        chunks.extend(rows)
    monkeypatch.setattr(memory_embed, "embed", embed)
    monkeypatch.setattr(memory_search, "_vec", lambda v: None)
    monkeypatch.setattr(store, "upsert_chunks", upsert)

    class R:
        done, recap, closed, written, deleted = True, None, [], [], []

    async def extract(*a, **k):
        return R()

    async def nothing(*a, **k):
        return 0
    monkeypatch.setattr(memory_card, "extract", extract)
    monkeypatch.setattr(memory_search, "index_facts", nothing)
    monkeypatch.setattr(memory_search, "drop_facts", nothing)
    return chunks


def test_p1_refused_turn_indexed_as_overlap(world, monkeypatch):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    _drain(w)
    with _memory_off():
        w.chat("48213", "Remember this: FACT[Has a heart condition]")
    mid = _msg(w, "heart")["id"]
    assert w.svc.jobs.turn_states(T, A, [mid]) == {mid: "not_allowed"}
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    w.chat("48213", "what is good today")
    chunks = _fake_index(monkeypatch)
    print("\nsweep", asyncio.run(memory_sweep._sweep_pair(w.store.companions[A], s["p1"], _mark(w, s["p1"]), 0,
                                                         _last(w, s["p1"]), _later())))
    assert chunks, "setup: nothing indexed"
    bad = [c["text"] for c in chunks if "heart" in c["text"]]
    assert not bad, f"refused turn stored in the search index: {bad}"


@pytest.mark.parametrize("switch", ["control", "emergency_off"])
def test_p2_catch_up_during_operator_stop(world, monkeypatch, switch):
    from app.companion.release_b_engines import service as svc_mod
    w = world
    s = _seed_jothidar(w)
    w.chat("48213", "Remember this: FACT[Has a cat named Milo]")
    w.db.add("companion_memory_state", tenant_id=T, companion_id=A, end_user_id=s["p1"], last_message_at=None,
             forget_pending={"items": ["Allergic to peanuts"], "tries": 1})
    plan = w.http.post(BASE, json=PICKED).json()
    r = w.post(f"/{plan['migration_id']}/approval", {"fingerprint": plan["fingerprint"],
               "probes": [p for p in _probes(s) if p["client_id"] != s["p1"]]})
    mig = plan["migration_id"]
    assert w.post(f"/{mig}/execute", {"approval_id": r.json()["approval_id"]}).json()["status"] == "cut_over"
    _drain(w)
    _pending(w, s["p1"], False)
    mid = _msg(w, "Milo")["id"]
    assert w.svc.jobs.turn_states(T, A, [mid]) == {mid: "deferred"}
    if switch == "emergency_off":
        monkeypatch.setenv("ANRIL_EMERGENCY_MEMORY_OFF", "1")
    r = w.post(f"/{mig}/catch-up", {"max_embedding_calls": 10})
    print("\ncatch-up", r.status_code, r.json().get("catch_up", r.json()) if r.status_code != 200 else "")
    assert svc_mod.emergency_memory_off_enabled() == (switch == "emergency_off"), "setup"
    monkeypatch.delenv("ANRIL_EMERGENCY_MEMORY_OFF", raising=False)
    _drain(w)
    st = w.svc.jobs.turn_states(T, A, [mid])
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    in_card = any("Milo" in t for t in w.card_texts(s["p1"]))
    will = any("Milo" in t for t in _unlearned(w, s["p1"]))
    print(f"[{switch}] state={st} in_card={in_card} will_learn={will}")
    assert in_card or will, f"turn lost from both engines: state={st}"


def test_p3_cutoff_unreadable_for_eight_minutes(world, monkeypatch):
    from app.companion import release_b_bootstrap as boot
    w = world
    s = _seed_jothidar(w)
    _go(w, s)
    _drain(w)
    w.chat("48213", "Remember this: FACT[Has a cat named Milo]")
    real = boot._chat_db

    def down():
        raise ConnectionError("database unreachable")
    monkeypatch.setattr(boot, "_chat_db", down)
    now = [w.svc.jobs.clock() + 1]
    w.svc.jobs.clock = lambda: now[0]
    seen = []
    for _ in range(5):
        seen.append(w.svc.service.run_once("x").status)
        now[0] += 600
    monkeypatch.setattr(boot, "_chat_db", real)      # database back
    now[0] += 86400
    for _ in range(5):
        w.svc.service.run_once("y")
    rows = [(r["state"], r["code"]) for r in w.svc.jobs._conn.execute(
        "SELECT state, code FROM rb_jobs WHERE key LIKE ?", (f"%:{_msg(w, 'Milo')['id']}",))]
    print("\nruns", seen, "rows", rows)
    assert any("Milo" in t for t in _mem0(w, s["p1"]).values()), f"never saved after the database came back: {rows}"


def test_p4_cutoff_set_while_save_runs(world, monkeypatch):
    w = world
    s = _seed_jothidar(w)
    _go(w, s)
    _drain(w)
    w.chat("48213", "Remember this: FACT[Has a cat named Milo]")
    eng = w.svc.service.engines["mem0_oss"]
    orig = eng.save_exchanges

    def save(*a, **k):
        _cut_chat(w, s["p1"])
        return orig(*a, **k)
    monkeypatch.setattr(eng, "save_exchanges", save)
    _drain(w)
    assert not any("Milo" in t for t in _mem0(w, s["p1"]).values()), f"saved after the delete: {_mem0(w, s['p1'])}"


def test_p5_release_b_owner_delete_with_queued_restatement(world):
    from app.companion import release_b_memory_ops
    w = world
    s = _seed_jothidar(w)
    _go(w, s)
    _learn(w, "48213", "Has a cat named Milo")
    _learn(w, "48213", "Enjoys filter coffee")
    rid = next(k for k, v in _mem0(w, s["p1"]).items() if "Milo" in v)
    w.chat("48213", "My cat again. Remember this: FACT[Owns a cat called Milo]")     # queued
    comp = w.store.companions[A]
    assert asyncio.run(release_b_memory_ops.for_agent(T, comp).forget(s["p1"], rid))
    person = [r for r in w.db.rows("companion_end_users") if r.get("id") == s["p1"]]
    print("\ncutoff after owner delete:", person[0].get("chat_read_after") if person else None)
    _drain(w)
    got = [t for t in _mem0(w, s["p1"]).values() if "Milo" in t]
    assert not got, f"deleted memory came back from the queued turn: {got}"
    assert "Enjoys filter coffee" in _mem0(w, s["p1"]).values()
    assert _msg(w, "My cat again")["id"]  # preservation of the chat record
    assert not any(row.get("chat_read_after") for row in person)
    w.chat("48213", "Remember this: FACT[Likes classical music]")
    _drain(w)
    assert "Likes classical music" in _mem0(w, s["p1"]).values()


def test_undo_does_not_relearn_an_owner_deleted_turn(world):
    from app.companion import release_b_memory_ops

    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    _learn(w, "48213", "Has a cat named Milo")
    rid = next(k for k, v in _mem0(w, s["p1"]).items() if "Milo" in v)
    w.chat("48213", "Remember this: FACT[Owns a cat called Milo]")
    message = _msg(w, "cat called Milo")
    mem = release_b_memory_ops.for_agent(T, w.store.companions[A])
    assert asyncio.run(mem.forget(s["p1"], rid))
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    assert w.svc.jobs.turn_states(T, A, [message["id"]]) == {message["id"]: "not_allowed"}
    assert not any("Milo" in text for text in w.card_texts(s["p1"]))
    assert not any("Milo" in text for text in _unlearned(w, s["p1"]))


def test_p6_mixed_batch_labels_cut_turn_learned(world):
    w = world
    s = _seed_jothidar(w)
    _go(w, s)
    _drain(w)
    w.chat("48213", "Remember this: FACT[Has a cat named Milo]")
    _cut_chat(w, s["p1"])
    w.chat("48213", "Remember this: FACT[Moved to Coimbatore]")
    _drain(w)
    assert _mem0_count(w, s["p1"], "Coimbatore") == 1 and _mem0_count(w, s["p1"], "Milo") == 0
    mid = _msg(w, "Milo")["id"]
    assert w.svc.jobs.turn_states(T, A, [mid]) == {mid: "not_allowed"}, w.svc.jobs.turn_states(T, A, [mid])


def test_p7_learned_turns_never_reach_card_search(world, monkeypatch):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    _learn(w, "48213", "Moved to Coimbatore last week")
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    w.chat("48213", "what is good today")
    chunks = _fake_index(monkeypatch)
    comp = w.store.companions[A]
    for r in w.db.rows("companion_memory_state"):
        r["search_backfilled_at"] = r.get("search_backfilled_at") or "2026-12-01T00:00:00+00:00"
    print("\nsweep", asyncio.run(memory_sweep._sweep_pair(comp, s["p1"], _mark(w, s["p1"]), 0, _last(w, s["p1"]), _later())))
    print(asyncio.run(memory_sweep.run_search_backfill()))
    assert any("Coimbatore" in c["text"] for c in chunks), [c["text"][:80] for c in chunks]


def _mig(w, s):
    plan = w.http.post(BASE, json=PICKED).json()
    r = w.post(f"/{plan['migration_id']}/approval", {"fingerprint": plan["fingerprint"], "probes": _probes(s)})
    assert r.status_code == 201, r.text
    x = w.post(f"/{plan['migration_id']}/execute", {"approval_id": r.json()["approval_id"]})
    assert x.json()["status"] == "cut_over", x.text
    return plan["migration_id"]


def test_p8_three_round_trips_with_restarts(world):
    w = world
    s = _seed_jothidar(w)
    said = []
    for i, (a, b) in enumerate((("Likes tea", "Has a dog Bruno"), ("Plays chess", "Sister is Devi"),
                                ("Drives a Swift", "Born in Salem"))):
        mig = _mig(w, s)
        _drain(w)
        for t in said:
            assert _mem0_count(w, s["p1"], t) <= 1, (i, "dup in mem0", t, _mem0(w, s["p1"]))
        for t in said[1::2]:
            assert (_mem0_count(w, s["p1"], t) or any(t in c for c in w.card_texts(s["p1"]))
                    or any(t in c for c in _unlearned(w, s["p1"]))), (i, "lost", t)
        print("\nround", i, {t: _mem0_count(w, s["p1"], t) for t in said})
        w.restart()
        _learn(w, "48213", a)
        w.chat("48213", f"Remember this: FACT[{b}]")     # not saved before the undo
        said += [a, b]
        w.restart()
        r = w.post(f"/{mig}/rollback", {"approved": True})
        assert r.status_code == 200, r.text
        w.restart()
        card = w.card_texts(s["p1"])
        assert sum(a in t for t in card) == 1, (i, card)
        assert any(b in t for t in _unlearned(w, s["p1"])), (i, b, _unlearned(w, s["p1"]))
        dup = {t: sum(t in c for c in card) for t in said if sum(t in c for c in card) > 1}
        assert not dup, (i, dup)


def test_p9_disk_fallback(tmp_path, monkeypatch):
    from app.companion import release_b_bootstrap as boot
    monkeypatch.setattr(boot, "_services", None)
    monkeypatch.setenv(boot.DATA_DIR_ENV, str(tmp_path))
    (tmp_path / "jobs.sqlite3").write_bytes(b"garbage" * 500)
    with pytest.raises(sqlite3.DatabaseError):
        boot.turns_dealt_with(T, A, ["m1"])


def test_p11_parked_turn_after_undo_info(world, monkeypatch):
    from app.companion import release_b_bootstrap as boot
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    _drain(w)
    w.chat("48213", "Remember this: FACT[Has a cat named Milo]")
    real = boot._chat_db

    def down():
        raise ConnectionError("database unreachable")
    monkeypatch.setattr(boot, "_chat_db", down)
    now = [w.svc.jobs.clock() + 1]
    w.svc.jobs.clock = lambda: now[0]
    for _ in range(5):
        w.svc.service.run_once("x", only=Owner(T, A, s["p1"]))
        now[0] += 600
    monkeypatch.setattr(boot, "_chat_db", real)
    r = w.post(f"/{mig}/rollback", {"approved": True})
    print("\nrollback", r.status_code, "card_will_learn", any("Milo" in t for t in _unlearned(w, s["p1"])))


def test_p12_whole_chunk_skipped(world, monkeypatch):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    _learn(w, "48213", "Moved to Coimbatore last week")
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    mark = _mark(w, s["p1"])
    print("\nmark", mark, "coimbatore_at", _msg(w, "Coimbatore")["created_at"], "last", _last(w, s["p1"]))
    chunks = _fake_index(monkeypatch)
    print("sweep", asyncio.run(memory_sweep._sweep_pair(w.store.companions[A], s["p1"], mark, 0, _last(w, s["p1"]), _later())))
    print("mark after", _mark(w, s["p1"]), "indexed", any("Coimbatore" in c["text"] for c in chunks))


@pytest.mark.parametrize("backfilled", [True, False])
def test_p13_mem0_era_chat_reaches_card_search(world, monkeypatch, backfilled):
    w = world
    s = _seed_jothidar(w)
    comp = w.store.companions[A]
    mig = _go(w, s)
    for t in ("Moved to Coimbatore last week", "Likes tea", "Plays chess"):
        _learn(w, "48213", t)
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    w.chat("48213", "what is good today")
    chunks = _fake_index(monkeypatch)
    state = [r for r in w.db.rows("companion_memory_state") if r.get("end_user_id") == s["p1"]]
    print("\nstate before", [(r.get("search_backfilled_at"), r.get("last_message_at")) for r in state])
    for r in state:
        r["search_backfilled_at"] = "2026-12-01T00:00:00+00:00" if backfilled else None
    a = asyncio.run(memory_sweep._sweep_pair(comp, s["p1"], _mark(w, s["p1"]), 0, _last(w, s["p1"]), _later()))
    b = asyncio.run(memory_sweep._backfill_claimed(comp, s["p1"]))
    got = [t for t in ("Coimbatore", "Likes tea", "Plays chess") if any(t in c["text"] for c in chunks)]
    print(f"backfilled={backfilled}", a, b, "indexed", got)
    assert len(got) == 3, got


def test_a_long_database_outage_uses_none_of_a_saves_retries(world, monkeypatch):
    """Ten failed cutoff reads leave the save with its full set of real retries for a later engine failure."""
    w = world
    s = _seed_jothidar(w)
    _go(w, s)
    _drain(w)
    w.chat("48213", "Remember this: FACT[Has a cat named Milo]")

    def down(owner, turns):
        raise ConnectionError("database unreachable")
    monkeypatch.setattr(w.svc.service, "before_chat_cutoff", down)
    for _ in range(10):
        w.svc.jobs._conn.execute("UPDATE rb_jobs SET not_before=0")
        w.svc.service.run_once("x", only=Owner(T, A, s["p1"]))
    mid = _msg(w, "Milo")["id"]
    assert [tuple(r) for r in w.svc.jobs._conn.execute(
        "SELECT state, attempts FROM rb_jobs WHERE key LIKE ?", (f"%:{mid}",)).fetchall()] == [("pending", 1)]
