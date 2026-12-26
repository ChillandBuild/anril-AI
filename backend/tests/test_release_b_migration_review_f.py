"""Fourth review round (24 Dec): the reviewer's probes, kept as regression tests, plus the per-message record
they led to. Card V1 learns from a watermark on, minus the turns another engine already learned or that
could not be kept when said (app.companion.memory_sweep.skipped_turns)."""
from datetime import datetime, timedelta, timezone

from contextlib import contextmanager

import pytest

from app.companion.lifecycle.runtime_router import EMERGENCY_OFF_ENV

from app.companion.release_b_engines.contract import Owner
from app.companion.release_b_engines.retention import run_retention
from tests.test_release_b_jothidar_migration_e2e import (  # noqa: F401
    A, BASE, PICKED, T, _engine_of, _mem0, _prepare_and_approve, _probes, _seed_jothidar, env, world)
from tests.test_release_b_migration_review_c import (
    ADMIN, _drain, _fail_once, _go, _learn, _mark, _mem0_count, _runner, _status)
from app.companion.agent_config import Actor

ACT = Actor(user_id="admin-1", role="system_admin")
NEW = "Remember this: FACT[Daughter is named Kavya]"


@contextmanager
def _memory_off():
    """Anril's emergency switch: what is said meanwhile may never be kept."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv(EMERGENCY_OFF_ENV, "1")
        yield


def _msg(w, needle):
    return next(m for m in w.db.rows("companion_messages") if m["role"] == "user" and needle in m["content"])


def _unlearned(w, person):
    """What Card V1's learner will still learn for this person: after its watermark, minus skipped turns."""
    from app.companion import memory_sweep
    later = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    turns = _runner(w).ctx.card_v1.unlearned_turns(T, A, person, later)
    skip = memory_sweep.skipped_turns(T, A, person, [t["id"] for t in turns])
    return [t["user"] for t in turns if t["id"] not in skip]


def _writer_calls(w, n, needle):
    return [r for r in w.net.requests[n:] if not r["url"].endswith(":embedContent") and not r.get("reply")
            and needle in str(r["body"])]


def test_rollback_retry_after_running_save_keeps_card_v1_turns(world):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    w.chat("48213", "Remember this: FACT[Moved to Coimbatore]")
    batch = w.svc.jobs.claim_batch("slow", only=Owner(T, A, s["p1"]))
    assert batch
    with pytest.raises(Exception, match="still running"):
        _runner(w).rollback(mig, T, A, actor=ACT, approved=True)
    assert _engine_of(w) == "card"
    _, rb, legacy = w.chat("48213", NEW)            # served and recorded by Card V1
    assert legacy and not rb
    assert any("Kavya" in t for t in _unlearned(w, s["p1"]))
    w.svc.jobs.done(batch, "slow", "stored")
    _runner(w).rollback(mig, T, A, actor=ACT, approved=True)
    print("\nwatermark", _mark(w, s["p1"]), "card turn at", _msg(w, "Kavya")["created_at"])
    assert any("Kavya" in t for t in _unlearned(w, s["p1"])), f"Card V1 will never learn it: {_unlearned(w, s['p1'])}"


def test_startup_recovery_of_an_unproven_undo_keeps_card_v1_turns(world, monkeypatch):
    w = world
    s = _seed_jothidar(w)
    _fail_once(monkeypatch, "_prove_switch")
    _fail_once(monkeypatch, "_write_back")
    mig, ap = _prepare_and_approve(w, s)
    w.post(f"/{mig}/execute", {"approval_id": ap["approval_id"]})
    assert _engine_of(w) == "card" and _status(w, mig) == "rolling_back"
    w.chat("48213", NEW)                            # hours of Card V1 chat before the next restart
    assert any("Kavya" in t for t in _unlearned(w, s["p1"]))
    w.restart()
    print("\nstatus after restart", _status(w, mig))
    print("\nwatermark", _mark(w, s["p1"]), "card turn at", _msg(w, "Kavya")["created_at"])
    assert any("Kavya" in t for t in _unlearned(w, s["p1"])), f"Card V1 will never learn it: {_unlearned(w, s['p1'])}"


def test_catch_up_does_not_learn_what_was_said_while_memory_was_off(world):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    with _memory_off():
        w.chat("48213", "Remember this: FACT[Has a heart condition]")
        _drain(w)
        assert _mem0_count(w, s["p1"], "heart") == 0
    r = w.post(f"/{mig}/catch-up", {"max_embedding_calls": 10})
    assert r.status_code == 200, r.text
    _drain(w)
    print("\n", r.json()["catch_up"])
    assert _mem0_count(w, s["p1"], "heart") == 0, _mem0(w, s["p1"])


def test_catch_up_after_queue_retention_does_not_pay_for_saved_turns_again(world):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    _learn(w, "48213", "Moved to Coimbatore last week")
    assert _mem0_count(w, s["p1"], "Coimbatore") == 1
    report = run_retention(w.svc, now=datetime.now(timezone.utc) + timedelta(days=31))
    assert report.queue_rows_removed and not report.memories_removed, report
    n = len(w.net.requests)
    r = w.post(f"/{mig}/catch-up", {"max_embedding_calls": 0})
    assert r.status_code == 200, r.text
    _drain(w)
    print("\n", r.json(), "\nmem0:", sorted(_mem0(w, s["p1"]).values()))
    calls = _writer_calls(w, n, "Coimbatore")
    assert not calls, f"{len(calls)} paid writer calls for an already saved turn; approved embeds=0"


def test_catch_up_does_not_resurrect_a_fact_the_person_deleted(world):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    _learn(w, "48213", "Moved to Coimbatore last week")
    rid = next(r for r, t in _mem0(w, s["p1"]).items() if "Coimbatore" in t)
    assert w.svc.service.forget_one("mem0_oss", Owner(T, A, s["p1"]), rid)        # the app's real delete
    run_retention(w.svc, now=datetime.now(timezone.utc) + timedelta(days=31))
    assert w.post(f"/{mig}/catch-up", {"max_embedding_calls": 0}).status_code == 200
    _drain(w)
    assert _mem0_count(w, s["p1"], "Coimbatore") == 0, _mem0(w, s["p1"])


def test_rollback_with_an_old_parked_turn_does_not_relearn_later_saved_turns(world):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    w.chat("48213", "Remember this: FACT[Has a cat named Milo]")
    batch = w.svc.jobs.claim_batch("x", only=Owner(T, A, s["p1"]))
    w.svc.jobs.park(batch, "x", "uncertain")
    _learn(w, "48213", "Moved to Coimbatore last week")
    assert _mem0_count(w, s["p1"], "Coimbatore") == 1
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    assert any("Coimbatore" in t for t in w.card_texts(s["p1"]))     # written back as a fact ...
    again = [t for t in _unlearned(w, s["p1"]) if "Coimbatore" in t]
    assert not again, f"... and Card V1 will also learn the turn: {again}"


def _pending(w, person):
    from tests.test_release_b_migration_review_c import _card_rows  # noqa: F401
    rows = [r for r in w.db.rows("companion_memory_state") if r.get("end_user_id") == person]
    if not rows:
        w.db.add("companion_memory_state", tenant_id=T, companion_id=A, end_user_id=person, forget_pending=None)
        rows = [r for r in w.db.rows("companion_memory_state") if r.get("end_user_id") == person]
    for r in rows:
        r["forget_pending"] = {"items": ["x"], "tries": 1}


def _go_without(w, s, skip):
    plan = w.http.post(BASE, json=PICKED).json()
    r = w.post(f"/{plan['migration_id']}/approval", {"fingerprint": plan["fingerprint"],
               "probes": [p for p in _probes(s) if p["client_id"] != skip]})
    assert r.status_code == 201, r.text
    done = w.post(f"/{plan['migration_id']}/execute", {"approval_id": r.json()["approval_id"]}).json()
    assert done["status"] == "cut_over", done
    return plan["migration_id"]


def test_rollback_does_not_skip_turns_of_a_person_held_back_at_the_switch(world):
    w = world
    s = _seed_jothidar(w)
    w.chat("48213", "Remember this: FACT[Has a dog named Bruno]")
    _pending(w, s["p1"])
    mig = _go_without(w, s, s["p1"])
    _drain(w)
    assert _mem0_count(w, s["p1"], "Bruno") == 0
    assert any("Bruno" in t for t in _unlearned(w, s["p1"]))
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    print("\nwatermark", _mark(w, s["p1"]), "bruno turn", _msg(w, "Bruno")["created_at"])
    assert any("Bruno" in t for t in _unlearned(w, s["p1"])), \
        f"neither engine will learn it: card facts={w.card_texts(s['p1'])} unlearned={_unlearned(w, s['p1'])}"


def test_rollback_does_not_write_back_while_a_forget_request_is_pending(world):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    _learn(w, "48213", "Ex wife is called Meena")
    _pending(w, s["p1"])
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    print("\ncard", w.card_texts(s["p1"]))
    assert "Ex wife is called Meena" not in w.card_texts(s["p1"])   # "Meena" alone also matches the seeded Meenakshi fact


def test_catch_up_hands_over_nothing_of_a_person_erased_after_the_switch(world):
    w = world
    s = _seed_jothidar(w)
    w.chat("48213", "Remember this: FACT[Has a dog named Bruno]")
    mig = _go(w, s)
    _drain(w)
    w.svc.service.erase_person(T, s["p1"])          # marker only: Card V1 chat rows stay (delete failed)
    assert w.post(f"/{mig}/catch-up", {"max_embedding_calls": 10}).status_code == 200
    _drain(w)
    assert _mem0_count(w, s["p1"], "") == 0, _mem0(w, s["p1"])


def test_card_v1_learner_skips_a_turn_mem0_already_learned(world, monkeypatch):
    """The real learner (the 02:00 sweep and memory_refresh both run _sweep_pair) after a round trip: the
    turn Mem0 saved is not sent to Card V1's extractor, the one Mem0 never saved is."""
    import asyncio
    from app.companion import memory_card, memory_sweep
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    _drain(w)        # finish the migration backlog before testing this chat turn
    w.chat("48213", "Remember this: FACT[Has a cat named Milo]")
    batch = w.svc.jobs.claim_batch("x", only=Owner(T, A, s["p1"]))
    w.svc.jobs.park(batch, "x", "blocked_before_dispatch")                 # Mem0 never saved this one
    _learn(w, "48213", "Moved to Coimbatore last week")       # this one it did
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    seen = []

    async def extract(tenant_id, companion, end_user_id, messages, *a, **k):
        seen.extend(m["content"] for m in messages if m["role"] == "user")
        raise RuntimeError("stop after reading")
    monkeypatch.setattr(memory_card, "extract", extract)
    comp = w.store.companions[A]
    last = max(m["created_at"] for m in w.db.rows("companion_messages") if m["end_user_id"] == s["p1"])
    asyncio.run(memory_sweep._sweep_pair(comp, s["p1"], _mark(w, s["p1"]), 0, last,
                                         datetime.now(timezone.utc) + timedelta(hours=1)))
    assert any("Milo" in t for t in seen), seen
    assert not any("Coimbatore" in t for t in seen), seen


def test_a_turn_said_while_memory_was_off_is_not_learned_by_card_v1_after_a_rollback(world):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    with _memory_off():
        w.chat("48213", "Remember this: FACT[Has a heart condition]")
        _drain(w)
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    assert not any("heart" in t for t in _unlearned(w, s["p1"])), _unlearned(w, s["p1"])


def test_a_mem0_save_that_finishes_after_the_undo_marks_its_turn_is_still_skipped_by_card_v1(world):
    """The save was running when the undo set Card V1's mark (so the mark sits before it). It then finishes:
    Card V1 must not learn it as well."""
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    _drain(w)        # finish the migration backlog before testing this chat turn
    w.chat("48213", "Remember this: FACT[Moved to Coimbatore]")
    batch = w.svc.jobs.claim_batch("slow", only=Owner(T, A, s["p1"]))
    with pytest.raises(Exception, match="still running"):
        _runner(w).rollback(mig, T, A, actor=ACT, approved=True)
    assert any("Coimbatore" in t for t in _unlearned(w, s["p1"]))      # not saved yet: Card V1's for now
    w.svc.jobs.done(batch, "slow", "stored")                          # the running save lands after all
    assert not any("Coimbatore" in t for t in _unlearned(w, s["p1"])), _unlearned(w, s["p1"])


def test_an_uncertain_save_cleaned_out_of_the_queue_is_not_sent_again_by_a_catch_up(world):
    """A parked save may already have been paid for and stored: a person decides, never a catch-up, even
    after the queue's clean-up removed its row."""
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    _drain(w)        # finish the migration backlog before testing this chat turn
    w.chat("48213", "Remember this: FACT[Has a cat named Milo]")
    batch = w.svc.jobs.claim_batch("x", only=Owner(T, A, s["p1"]))
    [job] = batch
    assert w.svc.jobs.begin_write(job, "x")
    assert w.svc.jobs.park(batch, "x", "uncertain")
    run_retention(w.svc, now=datetime.now(timezone.utc) + timedelta(days=31))
    n = len(w.net.requests)
    assert w.post(f"/{mig}/catch-up", {"max_embedding_calls": 10}).status_code == 200
    _drain(w)
    assert not _writer_calls(w, n, "Milo")


def test_a_second_run_does_not_send_mem0_a_turn_it_learned_in_the_first(world):
    """An old unsaved turn holds Card V1's mark back on the rollback, so the next run finds later turns past
    the mark again: the ones Mem0 learned the first time are not paid for twice."""
    from tests.test_release_b_migration_review_c import _again
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    w.chat("48213", "Remember this: FACT[Has a cat named Milo]")
    batch = w.svc.jobs.claim_batch("x", only=Owner(T, A, s["p1"]))
    w.svc.jobs.park(batch, "x", "uncertain")
    _learn(w, "48213", "Moved to Coimbatore last week")
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    run_retention(w.svc, now=datetime.now(timezone.utc) + timedelta(days=31))   # run again weeks later
    assert _again(w, s, mig)["status"] == "cut_over"
    _drain(w)
    import json
    handed = [r["key"] for r in w.svc.jobs._conn.execute("SELECT key, payload FROM rb_jobs").fetchall()
              if ":migration:" in r["key"] and "Coimbatore" in json.loads(r["payload"])["user"]]
    assert handed == [], handed            # not handed to Mem0 again (writer prompts list existing memories,
                                           # so counting writer calls that mention it would mislead) (writer prompts list existing memories, so
    assert _mem0_count(w, s["p1"], "Coimbatore") == 1, _mem0(w, s["p1"])


def test_chat_landing_while_the_undo_reads_a_person_is_left_for_card_v1(world, monkeypatch):
    from app.companion.migration import live_flow
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    _learn(w, "48213", "Moved to Coimbatore last week")       # everything after the mark is Mem0's
    orig, landed = live_flow.CardV1Store.unlearned_turns, []

    def read(self, tenant_id, agent_id, person, before):
        out = orig(self, tenant_id, agent_id, person, before)
        if person == s["p1"] and not landed:                   # a message arrives right after the read
            landed.append(1)
            w.db.add("companion_messages", id="msg-late", tenant_id=T, companion_id=A, end_user_id=s["p1"],
                     role="user", content="Remember this: FACT[Bought a scooter]",
                     created_at=(datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat())
        return out
    monkeypatch.setattr(live_flow.CardV1Store, "unlearned_turns", read)
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    assert landed
    assert _mark(w, s["p1"]) < next(m["created_at"] for m in w.db.rows("companion_messages") if m["id"] == "msg-late")


def test_card_v1_skips_dealt_with_turns_also_when_release_b_is_not_running(
    tmp_path, monkeypatch, release_b_backend, request,
):
    """Read durable turn states even while the Release B runtime is off or still starting."""
    from app.companion import release_b_bootstrap as boot
    from app.companion.release_b_engines.jobs import JobQueue
    monkeypatch.setattr(boot, "_services", None)
    queue_path = tmp_path / "jobs.sqlite3"
    if release_b_backend == "postgres":
        from app.config import settings
        queue_path = request.getfixturevalue("pg_target")
        monkeypatch.setattr(settings, "database_url", queue_path.dsn)
        monkeypatch.setenv(boot.STORAGE_ENV, "postgres")
    q = JobQueue(queue_path)
    q.set_turns("t1", "a1", "u1", ["m1"], "learned")
    q.set_turns("t1", "a1", "u1", ["m2"], "not_allowed")
    q.set_turns("t1", "a1", "u1", ["m3"], "deferred")
    q.close()
    monkeypatch.setenv(boot.DATA_DIR_ENV, str(tmp_path))
    assert boot.turns_dealt_with("t1", "a1", ["m1", "m2", "m3", "m4"]) == {"m1", "m2"}
    assert boot.turns_dealt_with("t2", "a1", ["m1"]) == set()          # another business's turn
    monkeypatch.setenv(boot.STORAGE_ENV, "local")
    monkeypatch.setenv(boot.DATA_DIR_ENV, str(tmp_path / "nowhere"))
    assert boot.turns_dealt_with("t1", "a1", ["m1"]) == set()


def test_a_deferred_turn_becomes_learned_but_a_final_state_never_changes(tmp_path):
    from app.companion.release_b_engines.jobs import JobQueue
    q = JobQueue(tmp_path / "jobs.sqlite3")
    q.set_turns("t", "a", "u", ["m1", "m2"], "deferred")
    q.set_turns("t", "a", "u", ["m1"], "learned")
    q.set_turns("t", "a", "u", ["m1"], "not_allowed")
    q.set_turns("t", "a", "u", ["m2"], "deferred")
    assert q.turn_states("t", "a", ["m1", "m2"]) == {"m1": "learned", "m2": "deferred"}
    q.erase("t", user_id="u")                                          # "forget me" takes the record too
    assert q.turn_states("t", "a", ["m1", "m2"]) == {}
    q.close()
