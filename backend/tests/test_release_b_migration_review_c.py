"""Migration safety, third round: what the 24 Dec adversarial review reproduced, one test each.

A rollback after the 7-day window, a save that died holding its lease, "forget me" during the copy or the
rollback, chat Card V1 had not learned yet at the switch, a short-lived forget request, a business that
shares memory across its characters, and a rollback blocked by a running save. All offline: fake Supabase,
local Qdrant, a bag-of-words embedding served over a mocked Google API.
"""

from __future__ import annotations

import asyncio
import threading
from datetime import datetime, timedelta, timezone

import pytest

from app.companion import engine
from app.companion.migration import live_flow
from app.companion.release_b_engines.contract import Owner
from app.routes import release_b_config
from tests.test_release_b_jothidar_migration_e2e import (  # noqa: F401  (fixtures)
    A, BASE, PICKED, T, _engine_of, _mem0, _prepare_and_approve, _probes, _seed_jothidar, env, world)


def _go(w, s) -> str:
    mig, ap = _prepare_and_approve(w, s)
    r = w.post(f"/{mig}/execute", {"approval_id": ap["approval_id"]})
    assert r.status_code == 200 and r.json()["status"] == "cut_over", r.text
    return mig


def _drain(w) -> None:
    for _ in range(8):
        if w.svc.service.run_once("worker").status == "idle":
            return


def _learn(w, user: str, text: str) -> None:
    w.chat(user, f"Remember this: FACT[{text}]")
    _drain(w)


def _status(w, mig: str) -> str:
    return release_b_config.get_migration_service()._load_migration_row(mig)["status"]


def _runner(w, wait: float = 0.0):
    runner = release_b_config._live_runner(w.svc)
    runner.ctx.lease_wait_seconds = wait
    return runner


ADMIN = {"user_id": "admin-1"}


def _mark(w, person: str) -> str | None:
    return {r["end_user_id"]: r.get("last_message_at") for r in w.db.rows("companion_memory_state")}.get(person)


def _msg_at(w, text: str) -> str:
    return [m for m in w.db.rows("companion_messages") if text in m["content"]][0]["created_at"]


# --- 1. the rollback window -----------------------------------------------------------------------------

def test_a_rollback_after_the_window_is_refused_and_changes_nothing(world, monkeypatch):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    _learn(w, "48213", "Moved to Coimbatore last week")
    card_before = sorted(w.card_texts(s["p1"]))
    later = (datetime.now(timezone.utc) + timedelta(days=8)).isoformat()
    monkeypatch.setattr(live_flow, "now_iso", lambda: later)
    r = w.post(f"/{mig}/rollback", {"approved": True})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "rollback_window_expired", r.text
    assert _status(w, mig) == "cut_over" and _engine_of(w) == "mem0_oss"
    assert sorted(w.card_texts(s["p1"])) == card_before            # nothing was written back
    w.restart()                                                      # and start-up is not blocked by it
    assert _engine_of(w) == "mem0_oss"


def test_a_rollback_begun_inside_the_window_is_finished_at_start_up_after_it(world, monkeypatch):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    _learn(w, "48213", "Moved to Coimbatore last week")
    down = {"on": True}
    real = live_flow.CardV1Store.insert_fact

    def insert_fact(self, *a, **k):
        if down["on"]:
            raise ConnectionError("Card V1 is unreachable")
        return real(self, *a, **k)
    monkeypatch.setattr(live_flow.CardV1Store, "insert_fact", insert_fact)
    with pytest.raises(ConnectionError):
        _runner(w).rollback(mig, T, A, actor=release_b_config._admin_actor(ADMIN), approved=True)
    assert _status(w, mig) == "rolling_back"
    down["on"] = False
    later = (datetime.now(timezone.utc) + timedelta(days=8)).isoformat()
    monkeypatch.setattr(live_flow, "now_iso", lambda: later)
    w.restart()                                       # the rollback began in time: start-up finishes it
    assert _status(w, mig) == "rolled_back" and _engine_of(w) == "card"
    assert any("Coimbatore" in t for t in w.card_texts(s["p1"]))


# --- 2. a save that died holding its lease ----------------------------------------------------------------

def test_a_save_that_died_holding_its_lease_does_not_block_start_up(world):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    w.chat("77001", "Remember this: FACT[Likes filter coffee]")
    assert w.svc.jobs.claim_batch("died-mid-save", only=Owner(T, A, s["p2"]))   # the process dies here
    from app.companion.migration.rollback import RollbackBlockedError
    with pytest.raises(RollbackBlockedError):
        _runner(w).rollback(mig, T, A, actor=release_b_config._admin_actor(ADMIN), approved=True)
    assert _engine_of(w) == "card"
    w.restart()                                       # nothing survives a restart: its lease is dead
    assert _status(w, mig) == "rolled_back" and _engine_of(w) == "card"
    assert (_mark(w, s["p2"]) or "") < _msg_at(w, "filter coffee")   # Card V1 still learns that turn


def test_an_expired_lease_is_not_waited_for(world):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    w.chat("77001", "Remember this: FACT[Likes filter coffee]")
    assert w.svc.jobs.claim_batch("died-mid-save", only=Owner(T, A, s["p2"]))
    w.svc.jobs._conn.execute("UPDATE rb_jobs SET lease_until=0 WHERE state='leased'")
    r = w.post(f"/{mig}/rollback", {"approved": True})
    assert r.status_code == 200, r.text
    assert _status(w, mig) == "rolled_back" and _engine_of(w) == "card"
    assert (_mark(w, s["p2"]) or "") < _msg_at(w, "filter coffee")


# --- 3. "forget me" during the copy ---------------------------------------------------------------------

P1_WORDS = ("Simha", "Meenakshi", "peanut")


def _forget_card_then_release_b(w, person: str) -> None:
    """The worst order: Card V1 rows go first, the Release B erase marker after (a second request racing)."""
    for t in ("companion_memory_facts", "companion_conversations", "companion_memory_state"):
        w.db.tables[t] = [r for r in w.db.rows(t) if r.get("end_user_id") != person]
    asyncio.run(engine._forget_release_b(T, person))


def test_forget_me_during_the_copy_leaves_nothing_and_embeds_nothing_after(world):
    w = world
    s = _seed_jothidar(w)
    mig, ap = _prepare_and_approve(w, s)
    start = w.net.embeds_seen
    done, th = {}, []

    def forget():
        _forget_card_then_release_b(w, s["p1"])
        done["n"] = len(w.net.embed_texts)

    def hook(seen):
        if seen == start + 1:                        # a real request: its own thread, mid-copy
            th.append(threading.Thread(target=forget))
            th[0].start()
            th[0].join(5)
    w.net.on_embed = hook
    w.net.fail_embeds_after = start + 3              # and the provider then fails: the run stops early
    w.post(f"/{mig}/execute", {"approval_id": ap["approval_id"]})
    w.net.on_embed = None
    th[0].join(30)
    assert "n" in done, "forget never finished"
    after = [t for t in w.net.embed_texts[done["n"]:] if any(k in t for k in P1_WORDS)]
    assert after == [], f"embedded after the forget: {after}"
    assert _mem0(w, s["p1"]) == {}, _mem0(w, s["p1"])


def test_forget_me_during_the_copy_on_a_successful_run_leaves_nothing(world):
    w = world
    s = _seed_jothidar(w)
    mig, ap = _prepare_and_approve(w, s)
    start = w.net.embeds_seen
    th = []

    def hook(seen):
        if seen == start + 1:
            th.append(threading.Thread(target=_forget_card_then_release_b, args=(w, s["p1"])))
            th[0].start()
            th[0].join(5)
    w.net.on_embed = hook
    w.post(f"/{mig}/execute", {"approval_id": ap["approval_id"]})
    w.net.on_embed = None
    th[0].join(30)
    assert _mem0(w, s["p1"]) == {}, _mem0(w, s["p1"])
    assert w.card_texts(s["p1"]) == set()


# --- 4. "forget me" during the rollback's write-back ------------------------------------------------------

def _cut_with_mem0_facts(w):
    s = _seed_jothidar(w)
    mig = _go(w, s)
    _learn(w, "48213", "Moved to Coimbatore last week")
    _learn(w, "48213", "Sister is called Kavya")
    assert len([t for t in _mem0(w, s["p1"]).values() if "Coimbatore" in t or "Kavya" in t]) == 2
    return s, mig


def test_forget_me_during_the_write_back_does_not_bring_facts_back(world, monkeypatch):
    w = world
    s, mig = _cut_with_mem0_facts(w)
    real = live_flow.CardV1Store.insert_fact
    fired = {}

    def insert_fact(self, t, a, p, text, **kw):
        if not fired:                                # "forget me" lands first, then this write
            fired["x"] = True
            th = threading.Thread(target=_forget_card_then_release_b, args=(w, p))
            th.start()
            th.join(20)
        return real(self, t, a, p, text, **kw)
    monkeypatch.setattr(live_flow.CardV1Store, "insert_fact", insert_fact)
    _runner(w).rollback(mig, T, A, actor=release_b_config._admin_actor(ADMIN), approved=True)
    assert w.card_texts(s["p1"]) == set(), f"forgotten person is back in Card V1: {w.card_texts(s['p1'])}"


def test_forget_me_whose_marker_lands_after_the_write_still_wins(world, monkeypatch):
    """Card V1 rows deleted, then this rollback writes, then the erase marker: the write must still go."""
    w = world
    s, mig = _cut_with_mem0_facts(w)
    real = live_flow.CardV1Store.insert_fact
    fired = {}

    def insert_fact(self, t, a, p, text, **kw):
        if fired:
            return real(self, t, a, p, text, **kw)
        fired["x"] = True
        w.db.tables["companion_memory_facts"] = [r for r in w.db.rows("companion_memory_facts")
                                                 if r.get("end_user_id") != p]
        out = real(self, t, a, p, text, **kw)        # lands after the Card V1 delete
        th = threading.Thread(target=lambda: asyncio.run(engine._forget_release_b(t, p)))
        th.start()
        th.join(20)
        return out
    monkeypatch.setattr(live_flow.CardV1Store, "insert_fact", insert_fact)
    _runner(w).rollback(mig, T, A, actor=release_b_config._admin_actor(ADMIN), approved=True)
    assert w.card_texts(s["p1"]) == set(), f"forgotten person is back in Card V1: {w.card_texts(s['p1'])}"


def test_forget_person_places_the_erase_marker_before_deleting_card_v1(monkeypatch):
    """Marker first: a rollback writing between the two steps is then always caught (by the marker or by
    the Card V1 delete that follows it)."""
    order = []

    async def rows(tenant, external):
        return [{"id": "person-1"}]

    async def card(tenant, pid):
        order.append("card_v1_delete")

    async def release_b(tenant, pid):
        order.append("release_b_erase_marker")
    monkeypatch.setattr(engine.store, "find_person_rows", rows)
    monkeypatch.setattr(engine.store, "forget_end_user", card)
    monkeypatch.setattr(engine, "forget_providers", lambda: [])
    monkeypatch.setattr(engine, "_forget_release_b", release_b)
    assert asyncio.run(engine.forget_person("tenant-x", "u42")) is True
    assert order == ["release_b_erase_marker", "card_v1_delete"], order


# --- 5. chat Card V1 had not learned yet at the switch ---------------------------------------------------

def test_chat_card_v1_had_not_learned_is_learned_by_mem0_after_the_switch(world):
    w = world
    s = _seed_jothidar(w)
    w.chat("48213", "Remember this: FACT[Adopted a dog named Bruno]")    # Card V1 learns in batches: not yet
    assert not any("Bruno" in t for t in w.card_texts(s["p1"]))
    _go(w, s)
    _drain(w)
    assert any("Bruno" in t for t in _mem0(w, s["p1"]).values()), _mem0(w, s["p1"])


def test_chat_card_v1_had_not_learned_survives_a_round_trip(world):
    w = world
    s = _seed_jothidar(w)
    w.chat("48213", "Remember this: FACT[Adopted a dog named Bruno]")
    mig = _go(w, s)
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200    # before Mem0 saved it
    assert (_mark(w, s["p1"]) or "") < _msg_at(w, "Bruno"), "Card V1's watermark passed a turn nobody learned"


def test_chat_card_v1_had_not_learned_and_mem0_saved_is_written_back_not_relearned(world):
    w = world
    s = _seed_jothidar(w)
    w.chat("48213", "Remember this: FACT[Adopted a dog named Bruno]")
    mig = _go(w, s)
    _drain(w)
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    assert sum("Bruno" in t for t in w.card_texts(s["p1"])) == 1
    assert (_mark(w, s["p1"]) or "") >= _msg_at(w, "Bruno")                     # not learned a second time


# --- 6. a forget request that is only pending for a while -------------------------------------------------

def _pending(w, person: str, on: bool) -> None:
    rows = [r for r in w.db.rows("companion_memory_state") if r.get("end_user_id") == person]
    if not rows:
        w.db.add("companion_memory_state", tenant_id=T, companion_id=A, end_user_id=person, forget_pending=None)
        rows = [r for r in w.db.rows("companion_memory_state") if r.get("end_user_id") == person]
    for r in rows:
        r["forget_pending"] = {"items": ["x"], "tries": 1} if on else None


def test_a_forget_request_pending_for_a_while_does_not_exclude_a_person_for_ever(world):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    assert _mem0(w, s["p2"])
    for on, expect_copy in ((True, False), (False, True), (True, False), (False, True)):
        _pending(w, s["p2"], on)
        r = w.post(f"/{mig}/catch-up", {"max_embedding_calls": 10})
        assert r.status_code == 200, r.text
        assert bool(_mem0(w, s["p2"])) is expect_copy, (on, r.json()["catch_up"], _mem0(w, s["p2"]))


# --- 7. a business that shares memory across its characters ------------------------------------------------

def test_a_business_sharing_memory_across_characters_is_refused_before_anything_runs(world):
    w = world
    s = _seed_jothidar(w)
    w.db.add("companion_tenant_settings", tenant_id=T, memory_scope="business")
    embeds = w.net.embeds_seen
    r = w.http.post(BASE, json=PICKED)                             # refused at the plan already: no plan, no approval
    assert r.status_code == 409, r.text
    assert "memory_scope_business_not_supported" in r.json()["detail"]["reasons"], r.text
    assert w.net.embeds_seen == embeds and _engine_of(w) == "card"


# --- 8. a rollback blocked by a save that is running ------------------------------------------------------

def test_a_blocked_rollback_sets_card_v1_watermarks_before_chat_moves(world):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    _learn(w, "48213", "Moved to Coimbatore last week")
    w.chat("77001", "Remember this: FACT[Likes filter coffee]")
    assert w.svc.jobs.claim_batch("other", only=Owner(T, A, s["p2"]))          # a save is running right now
    from app.companion.migration.rollback import RollbackBlockedError
    with pytest.raises(RollbackBlockedError):
        _runner(w).rollback(mig, T, A, actor=release_b_config._admin_actor(ADMIN), approved=True)
    assert _engine_of(w) == "card"
    assert (_mark(w, s["p1"]) or "") >= _msg_at(w, "Coimbatore"), "Card V1 would learn a Mem0 turn again"
    assert (_mark(w, s["p2"]) or "") < _msg_at(w, "filter coffee"), "Card V1 would skip the running turn"


def test_a_mem0_fact_gone_between_a_blocked_rollback_and_its_retry_goes_from_card_v1(world):
    """A save still running at the switch may delete a fact in Mem0 after it was written back."""
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    _learn(w, "48213", "Moved to Coimbatore last week")
    rid = [k for k, t in _mem0(w, s["p1"]).items() if "Coimbatore" in t][0]
    w.chat("77001", "Remember this: FACT[Likes filter coffee]")
    job = w.svc.jobs.claim_batch("other", only=Owner(T, A, s["p2"]))
    from app.companion.migration.rollback import RollbackBlockedError
    actor = release_b_config._admin_actor(ADMIN)
    with pytest.raises(RollbackBlockedError):
        _runner(w).rollback(mig, T, A, actor=actor, approved=True)
    assert any("Coimbatore" in t for t in w.card_texts(s["p1"]))
    w.svc.engines["mem0_oss"].forget_one(Owner(T, A, s["p1"]), rid)            # the late save removes it
    w.svc.jobs._conn.execute("UPDATE rb_jobs SET state='done' WHERE state='leased'")   # and finishes
    assert job
    _runner(w).rollback(mig, T, A, actor=actor, approved=True)
    assert not any("Coimbatore" in t for t in w.card_texts(s["p1"])), w.card_texts(s["p1"])
    assert _status(w, mig) == "rolled_back"


def test_a_forget_during_this_persons_own_embedding_ends_with_nothing_kept(world):
    """The forget arrives while this person's own fact is being embedded (the may-store check already
    passed) and the run then stops, so no catch-up follows. In one process Mem0's engine lock makes the
    forget wait for that write and wipe it; the migration's own after-step removal is the second net."""
    w = world
    s = _seed_jothidar(w)
    mig, ap = _prepare_and_approve(w, s)
    fired = {}

    def hook(_seen):
        if not fired and any(k in w.net.embed_texts[-1] for k in P1_WORDS):
            fired["x"] = True
            fired["thread"] = threading.Thread(target=_forget_card_then_release_b, args=(w, s["p1"]))
            fired["thread"].start()
            w.net.fail_embeds_after = w.net.embeds_seen      # and the run stops next: no catch-up runs
    w.net.on_embed = hook
    done = w.post(f"/{mig}/execute", {"approval_id": ap["approval_id"]}).json()
    w.net.on_embed = None
    fired["thread"].join(30)
    assert not fired["thread"].is_alive(), "the forget never finished"
    assert fired, "the forget never ran during one of p1's embeddings"
    assert done["status"] != "cut_over", done
    assert _mem0(w, s["p1"]) == {}, _mem0(w, s["p1"])


# --- 9. third review round (24 Dec): the same migration run again, and the hand-over --------------------

R = live_flow.LiveMigrationRunner


def _again(w, s, mig: str) -> dict:
    fp = w.http.get(f"{BASE}/{mig}/fingerprint").json()["fingerprint"]
    r = w.post(f"/{mig}/approval", {"fingerprint": fp, "probes": _probes(s)})
    assert r.status_code == 201, r.text
    r = w.post(f"/{mig}/execute", {"approval_id": r.json()["approval_id"]})
    assert r.status_code == 200, r.text
    return r.json()


def _fail_once(monkeypatch, name: str) -> None:
    orig, n = getattr(R, name), []

    def hook(self, *a, **k):
        if not n:
            n.append(1)
            raise ConnectionError("blip")
        return orig(self, *a, **k)
    monkeypatch.setattr(R, name, hook)


def test_a_second_rollback_of_the_same_migration_keeps_what_the_first_wrote_back(world):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    _learn(w, "48213", "Moved to Coimbatore last week")
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    assert "Moved to Coimbatore last week" in w.card_texts(s["p1"])
    assert _again(w, s, mig)["status"] == "cut_over"
    _drain(w)
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    assert "Moved to Coimbatore last week" in w.card_texts(s["p1"]), sorted(w.card_texts(s["p1"]))


def test_a_turn_handed_over_then_rolled_back_is_handed_over_again_on_the_next_run(world):
    w = world
    s = _seed_jothidar(w)
    w.chat("48213", "Remember this: FACT[Has a dog named Bruno]")
    mig = _go(w, s)                                   # handed to Mem0, not saved yet
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    assert _again(w, s, mig)["status"] == "cut_over"
    _drain(w)
    assert any("Bruno" in t for t in _mem0(w, s["p1"]).values()), _mem0(w, s["p1"])


def test_a_plain_retry_after_a_failed_proof_still_hands_the_turn_over(world, monkeypatch):
    w = world
    s = _seed_jothidar(w)
    w.chat("48213", "Remember this: FACT[Has a dog named Bruno]")
    _fail_once(monkeypatch, "_prove_switch")
    mig, ap = _prepare_and_approve(w, s)
    first = w.post(f"/{mig}/execute", {"approval_id": ap["approval_id"]}).json()
    assert first["status"] == "switch_not_proven_rolled_back", first
    assert _again(w, s, mig)["status"] == "cut_over"
    _drain(w)
    assert any("Bruno" in t for t in _mem0(w, s["p1"]).values()), _mem0(w, s["p1"])


def test_a_person_with_a_forget_request_pending_has_no_chat_handed_to_mem0(world):
    w = world
    s = _seed_jothidar(w)
    w.chat("48213", "Remember this: FACT[Ex wife is called Meena]")
    w.db.add("companion_memory_state", tenant_id=T, companion_id=A, end_user_id=s["p1"], last_message_at=None,
             forget_pending={"items": ["Ex wife is called Meena"], "tries": 1})
    plan = w.http.post(BASE, json=PICKED).json()
    r = w.post(f"/{plan['migration_id']}/approval", {"fingerprint": plan["fingerprint"],
                                                      "probes": [p for p in _probes(s) if p["client_id"] != s["p1"]]})
    assert r.status_code == 201, r.text
    done = w.post(f"/{plan['migration_id']}/execute", {"approval_id": r.json()["approval_id"]}).json()
    assert done["status"] == "cut_over", done
    _drain(w)
    assert not _mem0(w, s["p1"]), _mem0(w, s["p1"])


def test_a_chat_turn_at_the_moment_of_the_switch_is_queued_once(world, monkeypatch):
    w = world
    s = _seed_jothidar(w)
    orig = R._hand_over_unlearned

    def hook(self, *a, **k):                          # a customer chats right after the flip
        t = threading.Thread(target=lambda: w.chat("48213", "Remember this: FACT[Bought a blue car]"))
        t.start()
        t.join()
        return orig(self, *a, **k)
    monkeypatch.setattr(R, "_hand_over_unlearned", hook)
    _go(w, s)
    rows = w.svc.jobs._conn.execute("SELECT key, payload FROM rb_jobs").fetchall()
    car = [r["key"] for r in rows if "blue car" in r["payload"]]
    assert len(car) == 1, car


def test_a_failed_proof_whose_undo_hits_one_blip_leaves_chat_on_card_v1(world, monkeypatch):
    w = world
    s = _seed_jothidar(w)
    _fail_once(monkeypatch, "_prove_switch")
    _fail_once(monkeypatch, "_write_back")
    mig, ap = _prepare_and_approve(w, s)
    w.post(f"/{mig}/execute", {"approval_id": ap["approval_id"]})
    assert _engine_of(w) == "card", "an unproven Mem0 is serving chat"
    w.restart()                                       # and start-up finishes the undo
    assert _status(w, mig) in ("switch_not_proven_rolled_back", "rolled_back") and _engine_of(w) == "card"


# --- 10. checks on the third round's own fixes ---------------------------------------------------------

def _card_rows(w, person: str, text: str) -> int:
    return sum(1 for r in w.db.rows("companion_memory_facts")
               if r["tenant_id"] == T and r["companion_id"] == A and r["end_user_id"] == person
               and r.get("status") == "active" and r["text"] == text)


def _mem0_count(w, person: str, needle: str) -> int:
    return sum(1 for t in _mem0(w, person).values() if needle in t)


def test_two_round_trips_keep_one_copy_of_each_fact_in_each_engine(world):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    _learn(w, "48213", "Moved to Coimbatore last week")
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    assert _card_rows(w, s["p1"], "Moved to Coimbatore last week") == 1
    assert _again(w, s, mig)["status"] == "cut_over"
    _drain(w)
    assert _mem0_count(w, s["p1"], "Coimbatore") == 1, _mem0(w, s["p1"])
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    assert _card_rows(w, s["p1"], "Moved to Coimbatore last week") == 1, sorted(
        r["text"] for r in w.db.rows("companion_memory_facts") if r["end_user_id"] == s["p1"])


def test_a_turn_mem0_saved_before_a_rollback_is_not_handed_over_or_paid_for_again(world):
    w = world
    s = _seed_jothidar(w)
    w.chat("48213", "Remember this: FACT[Has a dog named Bruno]")    # Card V1 has not learned it
    mig = _go(w, s)
    _drain(w)                                                         # Mem0 saves the handed-over turn
    assert _mem0_count(w, s["p1"], "Bruno") == 1
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    assert _card_rows(w, s["p1"], "Has a dog named Bruno") == 1
    n = len(w.net.requests)
    assert _again(w, s, mig)["status"] == "cut_over"
    _drain(w)
    writers = [r for r in w.net.requests[n:] if not r["url"].endswith(":embedContent")
               and "Bruno" in str(r["body"])]
    assert writers == [], "the turn was handed to Mem0's writer a second time"
    assert _mem0_count(w, s["p1"], "Bruno") == 1, _mem0(w, s["p1"])


def test_a_turn_held_back_by_a_pending_forget_request_reaches_mem0_once_the_request_ends(world):
    w = world
    s = _seed_jothidar(w)
    w.chat("48213", "Remember this: FACT[Has a dog named Bruno]")
    w.db.add("companion_memory_state", tenant_id=T, companion_id=A, end_user_id=s["p1"], last_message_at=None,
             forget_pending={"items": ["Allergic to peanuts"], "tries": 1})
    plan = w.http.post(BASE, json=PICKED).json()
    r = w.post(f"/{plan['migration_id']}/approval", {"fingerprint": plan["fingerprint"],
                                                      "probes": [p for p in _probes(s) if p["client_id"] != s["p1"]]})
    assert r.status_code == 201, r.text
    mig = plan["migration_id"]
    assert w.post(f"/{mig}/execute", {"approval_id": r.json()["approval_id"]}).json()["status"] == "cut_over"
    _drain(w)
    assert _mem0_count(w, s["p1"], "Bruno") == 0
    for row in w.db.rows("companion_memory_state"):
        if row.get("end_user_id") == s["p1"]:
            row["forget_pending"] = None                              # the request is done
    assert w.post(f"/{mig}/catch-up", {"max_embedding_calls": 10}).status_code == 200
    _drain(w)
    assert _mem0_count(w, s["p1"], "Bruno") == 1, _mem0(w, s["p1"])


@pytest.mark.parametrize("step", ["_people_of_agent", "mark_learned_before"])
def test_one_blip_in_any_step_of_an_unproven_undo_leaves_chat_on_card_v1(world, monkeypatch, step):
    w = world
    s = _seed_jothidar(w)
    _fail_once(monkeypatch, "_prove_switch")
    owner = live_flow.CardV1Store if step == "mark_learned_before" else R
    orig, n = getattr(owner, step), []

    def hook(self, *a, **k):
        if not n and _status(w, mig) == "rolling_back":
            n.append(1)
            raise ConnectionError("blip")
        return orig(self, *a, **k)
    monkeypatch.setattr(owner, step, hook)
    mig, ap = _prepare_and_approve(w, s)
    w.post(f"/{mig}/execute", {"approval_id": ap["approval_id"]})
    assert n, f"{step} never ran during the undo"
    assert _engine_of(w) == "card", "an unproven Mem0 is serving chat"


def test_a_run_stopped_by_a_held_charge_finishes_once_an_operator_settles_it(world):
    """One Google 500 mid-copy: the charge may have been billed, so the run stops and a new approval is refused
    until an operator settles it. Then the same migration finishes with no fact copied twice."""
    w = world
    s = _seed_jothidar(w)
    mig, ap = _prepare_and_approve(w, s)
    w.net.fail_embeds_after = 2
    first = w.post(f"/{mig}/execute", {"approval_id": ap["approval_id"]}).json()
    w.net.fail_embeds_after = None
    assert first["status"] == "partial_failure" and _engine_of(w) == "card", first
    fp = w.http.get(f"{BASE}/{mig}/fingerprint").json()["fingerprint"]
    refused = w.post(f"/{mig}/approval", {"fingerprint": fp, "probes": _probes(s)})
    assert refused.status_code == 409 and "held_charges_unresolved:1" in refused.text, refused.text
    for h in w.svc.ledger.list_unresolved(T):
        w.svc.ledger.reconcile(h["reservation_id"], action="accept_full", actor_id="admin-1",
                               reason_code="checked_provider_dashboard")
    assert _again(w, s, mig)["status"] == "cut_over"
    texts = sorted(_mem0(w, s["p1"]).values())
    assert len(texts) == len(set(texts)) == 3, texts
