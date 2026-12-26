"""A batch of saves that stops half-way (25 Dec review): only the exchange that may already be paid for waits
for a person. The ones before it are finished, the ones never sent go back in the queue in order, a long batch
keeps its lease, and a forget that lands while a crashed save was running still removes what it stored.

Runs on local files and on Postgres: tests/release_b_pg_modules.py adds the Postgres run to every module that
names one of the stores, here JobQueue.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("mem0")

from app.companion.release_b_engines.contract import Exchange, Owner
from app.companion.release_b_engines.jobs import LEASE_SECONDS
from tests.test_release_b_startup import Network, _configure, _start, env  # noqa: F401

U1 = Owner("tenant-a", "agent-1", "user-1", "conv-1")
FACTS = ("Enjoys filter coffee", "Has a cat named Milo", "Likes classical music")
IDS = ["m1", "m2", "m3"]


def _queue(svc, facts=FACTS):
    eff = svc.config_store.resolve_effective(U1.tenant_id, U1.agent_id)
    said = datetime.now(timezone.utc) - timedelta(minutes=5)
    for n, fact in enumerate(facts, 1):
        at = said + timedelta(seconds=n)
        assert svc.service.record(eff, U1, Exchange(f"m{n}", f"FACT[{fact}]", "Noted.", at, "Asia/Kolkata",
                                                    at.date().isoformat()), flush_now=True) == "queued"


def _ready(facts=FACTS):
    net = Network()
    svc = _start(net)
    _configure(svc)
    _queue(svc, facts)
    return svc, net


def _jobs(svc):
    rows = svc.jobs._conn.execute("SELECT key, state FROM rb_jobs ORDER BY seq").fetchall()
    return {r["key"].rsplit(":", 1)[-1]: r["state"] for r in rows}


def _texts(svc):
    return sorted(r.text for r in svc.engines["mem0_oss"].list_records(U1))


def _states(svc):
    return svc.jobs.turn_states(U1.tenant_id, U1.agent_id, IDS)


def _on_exchange(svc, patch, target, act):
    """Run ``act(save)`` in place of the save of one exchange."""
    engine = svc.engines["mem0_oss"]
    save = engine._save_one

    def wrapped(identity, exchange, *args):
        if exchange.exchange_id == target:
            return act(lambda: save(identity, exchange, *args))
        return save(identity, exchange, *args)
    patch.setattr(engine, "_save_one", wrapped)


def _expire_leases(svc):
    svc.jobs._conn.execute("UPDATE rb_jobs SET lease_until=0 WHERE state='leased'")


@pytest.mark.parametrize("status", ["failed", "uncertain"])
def test_only_the_exchange_that_stopped_is_parked(env, monkeypatch, status):
    svc, _net = _ready()
    with monkeypatch.context() as patch:
        _on_exchange(svc, patch, "m2", lambda save: (status, "provider_timeout"))
        assert svc.service.run_once("w1").status == status
    assert _jobs(svc) == {"m1": "done", "m2": "parked", "m3": "pending"}
    assert _states(svc) == {"m1": "learned", "m2": "uncertain"}

    assert svc.service.run_once("w2", only=U1).status == "idle"    # the unsent one waits: a dead provider
    svc.jobs._conn.execute("UPDATE rb_jobs SET not_before=0")       # must not eat the queue one by one
    assert svc.service.run_once("w3").status == "stored"
    assert _jobs(svc) == {"m1": "done", "m2": "parked", "m3": "done"}
    assert _texts(svc) == [FACTS[0], FACTS[2]]


def test_finished_exchanges_are_recorded_before_the_next_one_starts(env, monkeypatch):
    svc, net = _ready()

    def crash(save):
        raise SystemExit("server killed")
    with monkeypatch.context() as patch:
        _on_exchange(svc, patch, "m3", crash)
        with pytest.raises(SystemExit):
            svc.service.run_once("w1")
    assert _states(svc) == {"m1": "learned", "m2": "learned", "m3": "writing"}

    _expire_leases(svc)
    sent = len(net.requests)
    svc.service.run_once("w2")
    assert _jobs(svc) == {"m1": "done", "m2": "done", "m3": "parked"}
    assert len(net.requests) == sent                                # nothing paid for twice
    assert _texts(svc) == sorted(FACTS[:2])


def test_a_long_batch_keeps_its_lease(env, monkeypatch):
    svc, _net = _ready()
    clock = {"now": svc.jobs.clock()}
    monkeypatch.setattr(svc.jobs, "clock", lambda: clock["now"])
    rival = []

    def slow(save):
        clock["now"] += LEASE_SECONDS * 0.7                         # three of these outlast one lease
        rival.append(svc.jobs.claim_batch("other-server"))
        return save()
    engine = svc.engines["mem0_oss"]
    original = engine._save_one
    monkeypatch.setattr(engine, "_save_one", lambda *args: slow(lambda: original(*args)))
    assert svc.service.run_once("w1").status == "stored"
    assert rival == [[], [], []]                                    # nobody else took work still being saved
    assert _jobs(svc) == dict.fromkeys(IDS, "done")
    assert _texts(svc) == sorted(FACTS)


def test_an_expired_lease_is_never_revived(env):
    svc, _net = _ready()
    batch = svc.jobs.claim_batch("w1")
    _expire_leases(svc)
    assert svc.jobs.begin_write(batch[0], "w1") is False
    taken = svc.jobs.claim_batch("w2")
    assert [j.key for j in taken] == [j.key for j in batch]
    assert svc.jobs.begin_write(batch[0], "w1") is False            # the old worker stays out
    assert svc.jobs.begin_write(taken[0], "w2") is True


@pytest.mark.parametrize("how", ["erase_marker", "chat_cutoff"])
def test_a_forget_during_a_crashed_save_removes_what_it_stored(env, monkeypatch, how):
    from app.companion.lifecycle.forgetting import hash_content
    svc, net = _ready(FACTS[:1])
    assert svc.service.run_once("w0").status == "stored"            # an older memory, saved normally
    eff = svc.config_store.resolve_effective(U1.tenant_id, U1.agent_id)
    at = datetime.now(timezone.utc) - timedelta(seconds=30)
    assert svc.service.record(eff, U1, Exchange("m2", f"FACT[{FACTS[1]}]", "Noted.", at, "Asia/Kolkata",
                                                at.date().isoformat()), flush_now=True) == "queued"

    def forget_then_crash(save):
        save()
        if how == "erase_marker":
            now = datetime.now(timezone.utc)
            svc.service.forgetting.create_marker(
                tenant_id=U1.tenant_id, end_user_id=U1.user_id, action_kind="forget_fact",
                content_hash=hash_content(FACTS[1]), target_ref_hash=None, cutoff_at=now.isoformat(), now=now)
        else:
            svc.service.before_chat_cutoff = lambda owner, turns: {"m2"} & set(turns)
        raise SystemExit("server killed before the clean-up")
    with monkeypatch.context() as patch:
        _on_exchange(svc, patch, "m2", forget_then_crash)
        with pytest.raises(SystemExit):
            # SystemExit skips `except Exception`; the clean-up in `finally` is skipped too, as in a real kill
            patch.setattr(svc.service, "_purge_blocked", lambda *a, **k: None)
            patch.setattr(svc.service, "_purge_cut", lambda *a, **k: None)
            svc.service.run_once("w1")
    assert _texts(svc) == sorted(FACTS[:2])                         # stored, and nobody cleaned it up

    _expire_leases(svc)
    sent = len(net.requests)
    svc.service.run_once("w2")
    assert _texts(svc) == [FACTS[0]]                                # the forgotten one goes, the older one stays
    assert len(net.requests) == sent
    assert _jobs(svc)["m2"] != "pending"


def test_tidy_up_leaves_a_person_alone_while_another_server_saves(env):
    svc, _net = _ready()
    assert svc.jobs.claim_batch("other-server")
    assert svc.service.run_upkeep_once(now=datetime.now(timezone.utc) + timedelta(days=8)) == "idle"



def test_unreadable_cutoff_after_save_leaves_cleanup_pending_without_recharging(env, monkeypatch):
    svc, net = _ready(FACTS[:1])

    def save_then_lose_cutoff(save):
        result = save()

        def unavailable(owner, turns):
            raise RuntimeError("synthetic cutoff outage")

        svc.service.before_chat_cutoff = unavailable
        return result

    _on_exchange(svc, monkeypatch, "m1", save_then_lose_cutoff)
    assert svc.service.run_once("w1").code == "chat_cutoff_recheck_unread"
    assert _states(svc) == {"m1": "writing"}
    assert _jobs(svc) == {"m1": "pending"}
    assert _texts(svc) == [FACTS[0]]

    svc.jobs._conn.execute("UPDATE rb_jobs SET not_before=0")
    svc.service.before_chat_cutoff = lambda owner, turns: set(turns)
    sent = len(net.requests)
    svc.service.run_once("w2")
    assert _texts(svc) == []
    assert _states(svc) == {"m1": "not_allowed"}
    assert len(net.requests) == sent
