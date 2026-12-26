"""Fifth review round (24 Dec): every place Card V1 reads chat honours the turn record, and an operator stop
at save time loses nothing. Includes crash and retry interleavings."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from app.companion import memory_card, memory_search, memory_sweep, store
from app.companion.release_b_engines.contract import Owner
from app.companion.release_b_engines.retention import run_retention
from tests.test_release_b_jothidar_migration_e2e import (  # noqa: F401
    A, BASE, PICKED, T, _engine_of, _mem0, _prepare_and_approve, _probes, _seed_jothidar, env, world)
from tests.test_release_b_migration_review_c import _drain, _go, _learn, _mark, _mem0_count, _pending, _runner
from tests.test_release_b_migration_review_f import _memory_off, _unlearned, _msg


def _roundtrip_with_skipped(w):
    """Mem0 learns Coimbatore, never saves Milo, refuses heart (memory off); then undo."""
    s = _seed_jothidar(w)
    mig = _go(w, s)
    w.chat("48213", "Remember this: FACT[Has a cat named Milo]")
    b = w.svc.jobs.claim_batch("x", only=Owner(T, A, s["p1"]))
    w.svc.jobs.park(b, "x", "uncertain")
    _learn(w, "48213", "Moved to Coimbatore last week")
    with _memory_off():
        w.chat("48213", "Remember this: FACT[Has a heart condition]")
        _drain(w)
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    assert not any("heart" in t or "Coimbatore" in t for t in _unlearned(w, s["p1"])), _unlearned(w, s["p1"])
    return s


def _last(w, p):
    return max(m["created_at"] for m in w.db.rows("companion_messages") if m["end_user_id"] == p)


def test_1_parked_retry_learns_skipped_turns(world, monkeypatch):
    w = world
    s = _roundtrip_with_skipped(w)
    comp = w.store.companions[A]
    later = datetime.now(timezone.utc) + timedelta(hours=1)

    async def fail(*a, **k):
        raise RuntimeError("card AI down")
    monkeypatch.setattr(memory_card, "extract", fail)
    out = asyncio.run(memory_sweep._sweep_pair(comp, s["p1"], _mark(w, s["p1"]), 2, _last(w, s["p1"]), later))
    print("sweep:", out)
    seen = []

    async def cap(tenant_id, companion, end_user_id, messages, *a, **k):
        seen.extend(m["content"] for m in messages)
        raise RuntimeError("stop")
    monkeypatch.setattr(memory_card, "extract", cap)
    print("retry:", asyncio.run(memory_sweep._retry_parked(comp, s["p1"], later)))
    bad = [t for t in seen if "heart" in t or "Coimbatore" in t]
    assert not bad, f"parked retry sends skipped turns to Card V1: {bad}"


def test_2_search_index_gets_refused_turn(world, monkeypatch):
    w = world
    s = _roundtrip_with_skipped(w)
    comp = w.store.companions[A]
    indexed, learned = [], []

    class R:
        done, recap, closed, written, deleted = True, None, [], [], []

    async def extract(tenant_id, companion, end_user_id, messages, *a, **k):
        learned.extend(m["content"] for m in messages)
        return R()

    async def index_messages(t, c, e, messages, zone, **k):
        indexed.extend(m["content"] for m in messages)
        return 0

    async def nothing(*a, **k):
        return 0
    monkeypatch.setattr(memory_card, "extract", extract)
    monkeypatch.setattr(memory_search, "index_messages", index_messages)
    monkeypatch.setattr(memory_search, "index_facts", nothing)
    monkeypatch.setattr(memory_search, "drop_facts", nothing)
    asyncio.run(memory_sweep._sweep_pair(comp, s["p1"], _mark(w, s["p1"]), 0, _last(w, s["p1"]),
                                         datetime.now(timezone.utc) + timedelta(hours=1)))
    assert not any("heart" in t for t in learned), learned
    assert not any("heart" in t for t in indexed), f"refused turn indexed for long-term search: {[t for t in indexed if 'heart' in t]}"


@pytest.mark.parametrize("switch", ["control", "emergency_off"])
def test_3_turn_said_while_allowed_refused_at_save_time(world, monkeypatch, switch):
    from app.companion.release_b_engines import service as svc_mod
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    w.chat("48213", "Remember this: FACT[Has a cat named Milo]")     # memory allowed when said
    if switch == "emergency_off":
        monkeypatch.setattr(svc_mod, "emergency_memory_off_enabled", lambda: True)
        _drain(w)
        monkeypatch.setattr(svc_mod, "emergency_memory_off_enabled", lambda: False)
    st = w.svc.jobs.turn_states(T, A, [_msg(w, "Milo")["id"]])
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    in_card = any("Milo" in t for t in w.card_texts(s["p1"]))
    will = any("Milo" in t for t in _unlearned(w, s["p1"]))
    print(f"\n[{switch}] state={st} in_card={in_card} will_learn={will}")
    assert in_card or will, f"turn lost from both engines: state={st}"


def test_4_save_lands_done_never_runs(world, monkeypatch):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    w.chat("48213", "Remember this: FACT[Has a cat named Milo]")

    def boom(*a, **k):
        raise SystemExit("process died before done()")
    orig = w.svc.jobs.done
    monkeypatch.setattr(w.svc.jobs, "done", boom)
    with pytest.raises(SystemExit):
        w.svc.service.run_once("dead", only=Owner(T, A, s["p1"]))
    monkeypatch.setattr(w.svc.jobs, "done", orig)
    w.svc.jobs._conn.execute("UPDATE rb_jobs SET lease_until=0 WHERE state='leased'")
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    n = sum("Milo" in t for t in w.card_texts(s["p1"]))
    will = any("Milo" in t for t in _unlearned(w, s["p1"]))
    assert not (n and will), f"written back ({n}) AND Card V1 will learn the same turn again"


@pytest.mark.parametrize("writer_outcome", ["stored_without_done", "uncertain"])
def test_5_deferred_uncertain_save_sent_again(world, monkeypatch, writer_outcome):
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
    jobs = lambda: [dict(r) for r in w.svc.jobs._conn.execute("SELECT key, payload, state FROM rb_jobs").fetchall()
                    if ":migration:" in r["key"] and r["key"].endswith(mid)]
    assert w.post(f"/{mig}/catch-up", {"max_embedding_calls": 10}).status_code == 200
    assert len(jobs()) == 1, jobs()
    writer = lambda n: [x for x in w.net.requests[n:] if not x["url"].endswith(":embedContent") and not x.get("reply")]
    n = len(w.net.requests)
    with monkeypatch.context() as patch:
        if writer_outcome == "uncertain":
            from app.companion.release_b_engines.contract import SaveOutcome
            engine = w.svc.engines["mem0_oss"]

            def uncertain(owner, exchanges, **kwargs):
                ids = [exchange.exchange_id for exchange in exchanges]
                offset = next(i for i, exchange_id in enumerate(ids) if exchange_id.endswith(f":{mid}"))
                return SaveOutcome("uncertain", completed_exchange_ids=ids[:offset], uncertain_exchange_id=ids[offset])

            patch.setattr(engine, "save_exchanges", uncertain)
        else:
            # The writer succeeds, but the lease is parked before it can be finalized.
            patch.setattr(w.svc.jobs, "done", lambda jobs_, wid, code=None: w.svc.jobs.park(jobs_, wid, "uncertain"))
        w.svc.service.run_once("x", only=Owner(T, A, s["p1"]))
    expected = "uncertain" if writer_outcome == "uncertain" else "learned"
    assert w.svc.jobs.turn_states(T, A, [mid]) == {mid: expected}
    first = len(writer(n))
    run_retention(w.svc, now=datetime.now(timezone.utc) + timedelta(days=31))
    assert jobs() == []
    r = w.post(f"/{mig}/catch-up", {"max_embedding_calls": 10})
    assert r.status_code == 200
    queued = [j["state"] for j in jobs()]
    n = len(w.net.requests)
    result = w.svc.service.run_once("y", only=Owner(T, A, s["p1"]))
    print("\nfirst writer calls", first, "| requeued", queued, "| second run", result.status, result.code,
          "writer calls", len(writer(n)))
    assert queued == [], f"uncertain save queued again: {queued}"


def test_6_diary_reads_refused_turn(world, monkeypatch):
    w = world
    s = _roundtrip_with_skipped(w)
    comp = w.store.companions[A]
    seen = []

    async def diary(tenant_id, companion, day, messages=None, **k):
        seen.extend(m["content"] for m in messages or [])
        return None
    monkeypatch.setattr(memory_card, "write_diary", diary)
    zone = asyncio.run(memory_sweep.zone_of(comp, s["p1"]))
    day = memory_card.local_day_of(_msg(w, "heart")["created_at"], zone)
    print("\ndiary:", asyncio.run(memory_sweep._close_day(comp, s["p1"], day, zone)))
    assert not any("heart" in t for t in seen), [t for t in seen if "heart" in t]


def test_7_reply_of_refused_turn_at_chunk_boundary(world, monkeypatch):
    w = world
    s = _roundtrip_with_skipped(w)
    comp = w.store.companions[A]
    rows = sorted((m for m in w.db.rows("companion_messages") if m["end_user_id"] == s["p1"]),
                  key=lambda m: m["created_at"])
    i = next(i for i, m in enumerate(rows) if m["role"] == "user" and "heart" in m["content"])
    reply = rows[i + 1]
    assert reply["role"] == "assistant"
    reply["content"] = "Sorry about your heart condition."
    # a full chunk ended on the refused user message: the next chunk starts with its reply
    w.db.add("companion_messages", id="next-u", tenant_id=T, companion_id=A, end_user_id=s["p1"], role="user",
             content="what's up", conversation_id=reply.get("conversation_id"),
             created_at=(datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat())
    seen = []

    async def cap(tenant_id, companion, end_user_id, messages, *a, **k):
        seen.extend(m["content"] for m in messages)
        raise RuntimeError("stop")
    monkeypatch.setattr(memory_card, "extract", cap)
    asyncio.run(memory_sweep._sweep_pair(comp, s["p1"], rows[i]["created_at"], 0, _last(w, s["p1"]),
                                         datetime.now(timezone.utc) + timedelta(hours=1)))
    assert not any("heart" in t for t in seen), seen


@pytest.mark.parametrize("path", ["rerun_before_undo", "undo_blocked_first"])
def test_8_crash_then_rerun(world, monkeypatch, path):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    w.chat("48213", "Remember this: FACT[Has a cat named Milo]")
    mid = _msg(w, "Milo")["id"]

    def boom(*a, **k):
        raise SystemExit("process died before done()")
    orig = w.svc.jobs.done
    monkeypatch.setattr(w.svc.jobs, "done", boom)
    with pytest.raises(SystemExit):
        w.svc.service.run_once("dead", only=Owner(T, A, s["p1"]))
    monkeypatch.setattr(w.svc.jobs, "done", orig)
    expire = lambda: w.svc.jobs._conn.execute("UPDATE rb_jobs SET lease_until=0 WHERE state='leased'")
    if path == "undo_blocked_first":
        with pytest.raises(Exception, match="still running"):
            _runner(w).rollback(mig, T, A, actor=__import__("app.companion.agent_config", fromlist=["Actor"]).Actor(
                user_id="admin-1", role="system_admin"), approved=True)
    expire()
    _drain(w)
    rows = [(r["state"], r["code"]) for r in w.svc.jobs._conn.execute(
        "SELECT state, code, key FROM rb_jobs WHERE key LIKE ?", (f"%{mid}",)).fetchall()]
    st = w.svc.jobs.turn_states(T, A, [mid])
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    n = sum("Milo" in t for t in w.card_texts(s["p1"]))
    will = any("Milo" in t for t in _unlearned(w, s["p1"]))
    print(f"\n[{path}] job={rows} turn={st} in_card={n} will_learn={will}")
    assert not (n and will)


def test_9_coimbatore_already_in_card(world):
    s = _roundtrip_with_skipped(world)
    assert any("Coimbatore" in t for t in world.card_texts(s["p1"])), world.card_texts(s["p1"])


def test_search_backfill_leaves_out_a_turn_that_may_not_be_kept(world, monkeypatch):
    w = world
    s = _roundtrip_with_skipped(w)
    indexed = []

    async def index_messages(t, c, e, messages, zone, **k):
        indexed.extend(m["content"] for m in messages)
        return len(messages)
    monkeypatch.setattr(memory_search, "index_messages", index_messages)
    asyncio.run(memory_sweep._backfill_pair(w.store.companions[A], s["p1"], _last(w, s["p1"])))
    assert any("Coimbatore" in t for t in indexed)           # learned by Mem0: still searchable chat
    assert not any("heart" in t for t in indexed), indexed   # said while memory was off: never indexed


def _cut_chat(w, person):
    """What an owner's memory delete does to the chat: nothing up to the person's newest message is read again."""
    edge = _last(w, person)
    rows = [r for r in w.db.rows("companion_end_users") if r.get("id") == person]
    if rows:
        rows[0]["chat_read_after"] = edge
    else:
        w.db.add("companion_end_users", id=person, tenant_id=T, chat_read_after=edge)
    return edge


def test_a_turn_queued_before_an_owner_delete_is_never_saved_to_mem0(world):
    """The delete-chat-history leak: the save queue holds its own copy of the words, so a save that runs after
    the owner's delete would still teach Mem0 what the person's chat no longer holds."""
    w = world
    s = _seed_jothidar(w)
    _go(w, s)
    w.chat("48213", "Remember this: FACT[Has a cat named Milo]")       # queued, not saved yet
    _cut_chat(w, s["p1"])
    n = len(w.net.requests)
    _drain(w)
    assert not any("Milo" in t for t in _mem0(w, s["p1"]).values()), _mem0(w, s["p1"])
    assert not [r for r in w.net.requests[n:] if "Milo" in str(r["body"])]          # not even sent to the writer
    assert w.svc.jobs.turn_states(T, A, [_msg(w, "Milo")["id"]]) == {_msg(w, "Milo")["id"]: "not_allowed"}
    _learn(w, "48213", "Moved to Coimbatore last week")                   # said after the delete: kept
    assert _mem0_count(w, s["p1"], "Coimbatore") == 1


def test_a_save_waits_when_the_chat_cutoff_cannot_be_read(world, monkeypatch):
    w = world
    s = _seed_jothidar(w)
    _go(w, s)
    _drain(w)
    w.chat("48213", "Remember this: FACT[Has a cat named Milo]")

    def down(owner, turns):
        raise ConnectionError("database unreachable")
    monkeypatch.setattr(w.svc.service, "before_chat_cutoff", down)
    w.svc.service.run_once("x", only=Owner(T, A, s["p1"]))
    assert not any("Milo" in t for t in _mem0(w, s["p1"]).values())       # not saved blind
    mid = _msg(w, "Milo")["id"]
    assert [r["state"] for r in w.svc.jobs._conn.execute("SELECT state FROM rb_jobs WHERE key LIKE ?",
                                                         (f"%:{mid}",)).fetchall()] == ["pending"]


def test_the_cutoff_is_read_on_the_databases_clock_not_the_app_servers(world):
    """The cutoff is the person's newest saved message. The app server's clock can run seconds ahead of the
    database's, so a turn is timed by its saved message, not by when the app saw it."""
    w = world
    s = _seed_jothidar(w)
    _go(w, s)
    _drain(w)
    w.chat("48213", "Remember this: FACT[Has a cat named Milo]")
    mid = _msg(w, "Milo")["id"]
    ahead = (datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat()
    for r in w.svc.jobs._conn.execute("SELECT key, payload FROM rb_jobs WHERE key LIKE ?", (f"%:{mid}",)).fetchall():
        p = json.loads(r["payload"]); p["observed_at"] = ahead
        w.svc.jobs._conn.execute("UPDATE rb_jobs SET payload=? WHERE key=?", (json.dumps(p), r["key"]))
    rows = [r for r in w.db.rows("companion_end_users") if r.get("id") == s["p1"]]
    edge = _msg(w, "Milo")["created_at"]              # the delete happened right after this message was saved
    if rows:
        rows[0]["chat_read_after"] = edge
    else:
        w.db.add("companion_end_users", id=s["p1"], tenant_id=T, chat_read_after=edge)
    _drain(w)
    assert not any("Milo" in t for t in _mem0(w, s["p1"]).values()), _mem0(w, s["p1"])
