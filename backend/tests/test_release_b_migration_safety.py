"""Migration safety: each test is one way the Card V1 -> Mem0 move could lose, duplicate or leak a memory.

Found by two independent reviews (24 Dec): rollback of a plan that never ran, moving again after a rollback,
a forget request before/after approval and mid-copy, catch-up with no running migration, a failure right
after the switch, a save still queued at rollback, a rollback killed between its Card V1 write and its
journal line, and two migration steps for one agent at once. All offline: fake Supabase, local Qdrant,
a bag-of-words embedding served over a mocked Google API.
"""

from __future__ import annotations

import threading

import pytest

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
    for _ in range(6):
        if w.svc.service.run_once("worker").status == "idle":
            return


def _card_rows(w, person: str) -> list[str]:
    return sorted(r["text"] for r in w.db.rows("companion_memory_facts")
                  if r["tenant_id"] == T and r["companion_id"] == A and r["end_user_id"] == person
                  and r.get("status") == "active")


def _status(w, mig: str) -> str:
    return release_b_config.get_migration_service()._load_migration_row(mig)["status"]


def _p1_probe(s):
    return [p for p in _probes(s) if p["client_id"] == s["p1"]]


# --- 1. rollback only for the migration that serves chat from Mem0 ---------------------------------------

def test_rollback_of_a_plan_that_never_ran_is_refused_and_changes_nothing(world):
    w = world
    s = _seed_jothidar(w)
    never_ran = w.http.post(BASE, json=PICKED).json()["migration_id"]
    _go(w, s)
    before = sorted(r["text"] for r in w.db.rows("companion_memory_facts"))
    r = w.post(f"/{never_ran}/rollback", {"approved": True})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "rollback_refused", r.text
    assert sorted(r["text"] for r in w.db.rows("companion_memory_facts")) == before
    assert _engine_of(w) == "mem0_oss"


# --- 2. moving again after a rollback ------------------------------------------------------------------

def test_moving_again_after_a_rollback_holds_each_fact_once_and_keeps_card_v1_deletions(world):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    # On Card V1 again, the person's peanut fact is deleted before the second move.
    w.db.tables["companion_memory_facts"] = [r for r in w.db.rows("companion_memory_facts") if r["id"] != s["peanut"]]
    plan = w.http.post(BASE, json=PICKED).json()
    assert plan["import_embedding_calls"] == 3, plan
    ap = w.post(f"/{plan['migration_id']}/approval", {"fingerprint": plan["fingerprint"], "probes": _probes(s)})
    assert ap.status_code == 201, ap.text
    r = w.post(f"/{plan['migration_id']}/execute", {"approval_id": ap.json()["approval_id"]}).json()
    assert r["status"] == "cut_over", r
    texts = list(_mem0(w, s["p1"]).values())
    assert len(texts) == len(set(texts)), texts                         # nothing held twice
    assert not any("peanut" in t.lower() for t in texts), texts          # the deletion is not undone
    assert any("Simha" in t for t in texts)


# --- 3. a forget request still pending ------------------------------------------------------------------

def _forget_pending(w, person):
    w.db.add("companion_memory_state", tenant_id=T, companion_id=A, end_user_id=person, last_message_at=None,
             forget_pending={"items": ["x"], "tries": 1})

def test_a_forget_request_before_the_plan_excludes_that_person_and_nothing_of_theirs_is_embedded(world):
    w = world
    s = _seed_jothidar(w)
    _forget_pending(w, s["p2"])
    plan = w.http.post(BASE, json=PICKED).json()
    assert plan["preflight"]["people_excluded_forget_pending"] == 1, plan
    assert plan["import_embedding_calls"] == 3, plan                     # p2's fact is not even priced
    ap = w.post(f"/{plan['migration_id']}/approval", {"fingerprint": plan["fingerprint"], "probes": _p1_probe(s)})
    assert ap.status_code == 201, ap.text
    before = len(w.net.embed_texts)
    r = w.post(f"/{plan['migration_id']}/execute", {"approval_id": ap.json()["approval_id"]}).json()
    assert r["status"] == "cut_over", r
    assert not _mem0(w, s["p2"])
    assert not any("Trichy" in t for t in w.net.embed_texts[before:]), "p2's fact was sent to Google"


def test_a_forget_request_after_approval_is_never_copied(world):
    """The independent reviewer's probe: approve, person 2 asks to be forgotten, execute."""
    w = world
    s = _seed_jothidar(w)
    mig, ap = _prepare_and_approve(w, s)
    _forget_pending(w, s["p2"])
    before = len(w.net.embed_texts)
    r = w.post(f"/{mig}/execute", {"approval_id": ap["approval_id"]})
    assert r.status_code == 200, r.text
    assert not _mem0(w, s["p2"])
    # (the admin's probe question "Where do I work as a clerk?" is embedded; p2's own fact never is)
    assert not any("Trichy" in t for t in w.net.embed_texts[before:])
    # p2's probe can no longer be satisfied, so this run must not switch on an unproven copy.
    assert r.json()["status"] != "cut_over" and _engine_of(w) == "card", r.json()


def test_a_forget_request_during_the_copy_stops_that_person_and_removes_any_copy(world):
    w = world
    s = _seed_jothidar(w)
    plan = w.http.post(BASE, json=PICKED).json()
    ap = w.post(f"/{plan['migration_id']}/approval", {"fingerprint": plan["fingerprint"], "probes": _p1_probe(s)})
    fired = []

    def ask_mid_copy(count):
        if not fired:
            fired.append(count)
            _forget_pending(w, s["p2"])
    w.net.on_embed = ask_mid_copy
    r = w.post(f"/{plan['migration_id']}/execute", {"approval_id": ap.json()["approval_id"]}).json()
    w.net.on_embed = None
    assert r["status"] == "cut_over", r
    assert not _mem0(w, s["p2"]), "a person who asked to be forgotten mid-copy still has memories in Mem0"


def test_a_rollback_adds_nothing_for_a_person_with_a_forget_request_pending(world):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    w.chat("48213", "Remember this: FACT[Moved to Coimbatore last week]")
    _drain(w)
    _forget_pending(w, s["p1"])
    r = w.post(f"/{mig}/rollback", {"approved": True}).json()
    assert "Moved to Coimbatore last week" not in _card_rows(w, s["p1"]), r
    assert r["card_v1_writes"]["skipped_forget_pending"] >= 1, r


# --- 4. catch-up ------------------------------------------------------------------------------------

def test_catch_up_is_refused_before_a_run_and_after_a_rollback_and_spends_nothing(world):
    w = world
    s = _seed_jothidar(w)
    planned = w.http.post(BASE, json=PICKED).json()["migration_id"]
    n = w.net.embed_count()
    r = w.post(f"/{planned}/catch-up", {"max_embedding_calls": 10})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "catch_up_not_allowed", r.text
    assert w.net.embed_count() == n and not _mem0(w, s["p1"])
    mig = _go(w, s)
    w.chat("48213", "Remember this: FACT[Moved to Coimbatore last week]")
    _drain(w)
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
    n = w.net.embed_count()
    r = w.post(f"/{mig}/catch-up", {"max_embedding_calls": 10})
    assert r.status_code == 409 and w.net.embed_count() == n, r.text
    assert sum(1 for r in w.db.rows("companion_memory_facts") if "Coimbatore" in r["text"]) == 1


# --- 5. a failure right after the switch ------------------------------------------------------------

def test_a_timeout_in_the_final_catch_up_switches_back_and_a_restart_stays_on_card_v1(world, monkeypatch):
    """The independent reviewer's probe: the final catch-up raises after the engine has flipped."""
    w = world
    s = _seed_jothidar(w)
    mig, ap = _prepare_and_approve(w, s)
    real = live_flow.LiveMigrationRunner._catch_up

    def outage(self, *a, **k):
        if _engine_of(w) == "mem0_oss":
            raise TimeoutError("offline simulated outage during final catch-up")
        return real(self, *a, **k)
    monkeypatch.setattr(live_flow.LiveMigrationRunner, "_catch_up", outage)
    r = w.post(f"/{mig}/execute", {"approval_id": ap["approval_id"]}).json()
    assert r["status"] == "switch_not_proven_rolled_back" and r["serving_engine"] == "card", r
    w.restart()
    assert _engine_of(w) == "card"
    assert set(_card_rows(w, s["p1"])) >= {"Born in Madurai, rasi is Simha", "Allergic to peanuts"}


def test_if_switching_back_also_fails_the_next_start_up_finishes_it_before_any_chat(world, monkeypatch):
    w = world
    s = _seed_jothidar(w)
    mig, ap = _prepare_and_approve(w, s)
    real_cu, real_rb = live_flow.LiveMigrationRunner._catch_up, live_flow.LiveMigrationRunner._rollback

    def outage(self, *a, **k):
        if _engine_of(w) == "mem0_oss":
            raise TimeoutError("final catch-up timed out")
        return real_cu(self, *a, **k)

    def rollback_dies(self, *a, **k):
        raise ConnectionError("Supabase unreachable")
    monkeypatch.setattr(live_flow.LiveMigrationRunner, "_catch_up", outage)
    monkeypatch.setattr(live_flow.LiveMigrationRunner, "_rollback", rollback_dies)
    r = w.post(f"/{mig}/execute", {"approval_id": ap["approval_id"]}).json()
    assert r["status"] == "switching" and "rollback_error" in r, r
    assert _status(w, mig) == "switching"
    monkeypatch.setattr(live_flow.LiveMigrationRunner, "_catch_up", real_cu)
    monkeypatch.setattr(live_flow.LiveMigrationRunner, "_rollback", real_rb)
    w.restart()                                                          # recovery runs inside start()
    assert _engine_of(w) == "card"
    assert _status(w, mig) == "switch_not_proven_rolled_back"


# --- 6. a save still queued when the rollback starts ------------------------------------------------

def test_a_turn_mem0_never_saved_is_left_for_card_v1_to_learn_not_lost(world):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    w.chat("48213", "Remember this: FACT[Moved to Coimbatore last week]")       # queued, worker not run
    r = w.post(f"/{mig}/rollback", {"approved": True}).json()
    assert r["card_v1_writes"]["turns_left_for_card_v1"] >= 1, r
    assert "Moved to Coimbatore last week" not in _card_rows(w, s["p1"])        # Mem0 never stored it
    # Card V1's next refresh reads everything after the watermark (none set: everything): the Coimbatore
    # turn is still unread. (This fixture seeds Card V1 facts with no watermark, so the switch handed p1's
    # whole chat to Mem0 and the rollback leaves all of it to Card V1.)
    mark = next((x["last_message_at"] for x in w.db.rows("companion_memory_state")
                 if x["end_user_id"] == s["p1"]), None) or ""
    unread = [m["content"] for m in w.db.rows("companion_messages")
              if m["end_user_id"] == s["p1"] and m["companion_id"] == A and m["created_at"] > mark]
    assert any("Coimbatore" in c for c in unread), (mark, unread)
    # The parked Mem0 job never runs later.
    assert not w.svc.jobs.unsaved_for_agent(T, A, "mem0_oss")


def test_a_turn_mem0_did_save_is_written_back_and_not_learned_again(world):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    w.chat("48213", "Remember this: FACT[Moved to Coimbatore last week]")
    _drain(w)
    w.post(f"/{mig}/rollback", {"approved": True})
    assert "Moved to Coimbatore last week" in _card_rows(w, s["p1"])
    mark = next(x["last_message_at"] for x in w.db.rows("companion_memory_state") if x["end_user_id"] == s["p1"])
    unread = [m["content"] for m in w.db.rows("companion_messages")
              if m["end_user_id"] == s["p1"] and m["companion_id"] == A and m["created_at"] > mark]
    assert not any("Coimbatore" in c for c in unread), unread


# --- 7. a rollback killed half way --------------------------------------------------------------------

def test_a_rollback_killed_between_its_card_v1_write_and_its_journal_line_does_not_duplicate(world, monkeypatch):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    w.chat("48213", "Remember this: FACT[Moved to Coimbatore last week]")
    _drain(w)
    real = live_flow.LiveMigrationRunner._rollback_journal

    class Dies:
        def __init__(self, c):
            self.c = c

        def execute(self, q, *a):
            if q.startswith("INSERT"):
                raise SystemExit("process killed after the Card V1 write")
            return self.c.execute(q, *a)

        def close(self):
            self.c.close()
    monkeypatch.setattr(live_flow.LiveMigrationRunner, "_rollback_journal", lambda self: Dies(real(self)))
    with pytest.raises(BaseException):
        w.post(f"/{mig}/rollback", {"approved": True})
    monkeypatch.setattr(live_flow.LiveMigrationRunner, "_rollback_journal", real)
    assert _status(w, mig) == "rolling_back"
    w.restart()                                                          # start-up finishes it
    assert _status(w, mig) == "rolled_back" and _engine_of(w) == "card"
    assert sum(1 for r in w.db.rows("companion_memory_facts") if "Coimbatore" in r["text"]) == 1
    w.assert_card_rows_valid()


# --- 8. one step per agent at a time -----------------------------------------------------------------

def test_a_second_step_for_the_same_agent_is_refused_while_one_runs(world):
    w = world
    s = _seed_jothidar(w)
    mig = _go(w, s)
    runner = release_b_config._live_runner(w.svc)
    held, release = threading.Event(), threading.Event()

    def hold():
        with runner._agent_lock(T, A):
            held.set()
            release.wait(5)
    t = threading.Thread(target=hold)
    t.start()
    held.wait(5)
    try:
        r = w.post(f"/{mig}/rollback", {"approved": True})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "migration_busy", r.text
        assert _engine_of(w) == "mem0_oss"
    finally:
        release.set()
        t.join()
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 200
