"""The upkeep wired into the real Release B runtime (real stores, real Mem0, scripted network): recall skips an
expired card, the weekly tidy-up runs in the worker's turn through the spending ledger, and every forget and
erase path clears the archive too."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

import httpx
import pytest

pytest.importorskip("mem0")

from app.companion import release_b_backup as rbb
from app.companion.release_b_engines.contract import Owner
from app.companion.release_b_engines import upkeep as up
from tests.test_release_b_startup import NOW, Network, _configure, _save, _start, env  # noqa: F401

ENGINE = "mem0_oss"
U1 = Owner("tenant-a", "agent-1", "user-1", "conv-1")


class TidyNetwork(Network):
    """Answers the tidy-up's writer call with a plan naming cards by their text; everything else as before."""

    def __init__(self, plan=None):
        super().__init__()
        self.plan, self.tidy_prompts = plan or {}, []

    def handler(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else {}
        system = (body.get("messages") or [{}])[0].get("content", "") if isinstance(body, dict) else ""
        if not system.startswith("You tidy one person's"):
            return super().handler(req)
        self.requests.append({"url": str(req.url), "body": body, "auth": req.headers.get("authorization", "")})
        cards = body["messages"][-1]["content"]
        self.tidy_prompts.append(cards)
        num = {m.group(2): int(m.group(1)) for m in re.finditer(r"^(\d+)\. \[[^\]]*\] (.+)$", cards, re.M)}
        plan = {"expire": [{"card": num[t], "after": d} for t, d in self.plan.get("expire", {}).items() if t in num],
                "superseded": [num[t] for t in self.plan.get("superseded", []) if t in num],
                "merge": [{"cards": [num[t] for t in texts], "text": merged}
                          for texts, merged in self.plan.get("merge", []) if all(t in num for t in texts)]}
        if self.plan.get("status"):
            return httpx.Response(self.plan["status"], json={"error": {"message": "test outage"}})
        return httpx.Response(200, json={
            "model": body["model"], "provider": "OpenAI",
            "choices": [{"message": {"role": "assistant", "content": self.plan.get("raw") or json.dumps(plan)},
                         "finish_reason": self.plan.get("finish", "stop")}],
            "usage": {"prompt_tokens": 300, "completion_tokens": 30, "cost": 0.0003, "is_byok": False}})


def _now():
    """Real time: the job queue stamps chat activity with the real clock, so runs are timed against it too."""
    return datetime.now(timezone.utc)


def _texts(svc, owner=U1):
    return sorted(r.text for r in svc.engines[ENGINE].list_records(owner))


def _ids(svc, owner=U1):
    return {r.text: r.record_id for r in svc.engines[ENGINE].list_records(owner)}


LASTING = ("Has a dog", "Likes filter coffee")   # cards no plan touches, so a plan stays under the removal cap


def _world(plan=None, facts=("Exam on 10 March", "Lives in Chennai", "Moved to Coimbatore") + LASTING):
    net = TidyNetwork(plan)
    svc = _start(net)
    _configure(svc, ENGINE)
    for n, fact in enumerate(facts):
        _save(svc, ENGINE, f"e{n}", fact)
    return svc, net


def test_recall_skips_a_card_whose_date_has_passed(env):
    svc, _net = _world()
    ids = _ids(svc)
    svc.service.upkeep.set_expiry(U1, {ids["Exam on 10 March"]: (NOW.date() - timedelta(days=1)).isoformat()},
                                  up.ZoneInfo("UTC"))
    eff = svc.config_store.resolve_effective("tenant-a", "agent-1")
    got = svc.service.retrieve(eff, U1, "Exam on 10 March", now=NOW, turn_key="t-recall")
    assert "Exam on 10 March" not in [i.text for i in got.items] and "Exam on 10 March" not in got.context_text
    assert got.items                                         # the other cards still come back


def test_weekly_tidy_up_archives_and_deletes_through_the_ledger(env):
    svc, net = _world({"expire": {"Exam on 10 March": "2026-03-10"}, "superseded": ["Lives in Chennai"]})
    spent = svc.ledger.summary("tenant-a")
    result = svc.service.run_upkeep_once("w", now=_now())
    assert result == "tidied" and len(net.tidy_prompts) == 1
    assert _texts(svc) == sorted(("Moved to Coimbatore",) + LASTING)
    assert {r["text"]: r["reason"] for r in svc.service.upkeep.archived(U1)} == {
        "Exam on 10 March": "expired", "Lives in Chennai": "superseded"}
    assert svc.ledger.summary("tenant-a") != spent             # the call went through the spending ledger
    assert svc.service.run_upkeep_once("w", now=_now()) == "idle"  # once a week, not again straight away


def test_tidy_up_waits_for_new_chat_and_a_week(env):
    svc, net = _world()
    t0 = _now()
    assert svc.service.run_upkeep_once("w", now=t0) == "tidied"
    later = t0 + timedelta(seconds=up.TIDY_EVERY_SECONDS + 60)
    assert svc.service.run_upkeep_once("w", now=later) == "idle"          # no chat since: nothing to do
    _save(svc, ENGINE, "e9", "Bought a new scooter")
    assert svc.service.run_upkeep_once("w", now=t0 + timedelta(days=1)) == "idle"   # chat, but not a week yet
    assert svc.service.run_upkeep_once("w", now=later + timedelta(days=1)) == "tidied"
    assert len(net.tidy_prompts) == 2


@pytest.mark.parametrize("wipe", ["forget_all", "erase_person", "erase_agent", "erase_tenant"])
def test_every_erase_path_clears_the_archive(env, wipe):
    svc, _net = _world({"superseded": ["Lives in Chennai"]})
    svc.service.run_upkeep_once("w", now=_now())
    assert svc.service.upkeep.archived(U1)
    {"forget_all": lambda: svc.service.forget_all(ENGINE, U1),
     "erase_person": lambda: svc.service.erase_person("tenant-a", "user-1"),
     "erase_agent": lambda: svc.service.erase_agent("tenant-a", "agent-1"),
     "erase_tenant": lambda: svc.service.erase_tenant("tenant-a")}[wipe]()
    assert svc.service.upkeep.archived(U1) == []


def test_forgetting_one_card_removes_its_archived_copy(env):
    svc, _net = _world({"superseded": ["Lives in Chennai"]})
    svc.service.run_upkeep_once("w", now=_now())
    _save(svc, ENGINE, "e7", "Lives in Chennai")                       # said again later, so a live card again
    svc.service.forget_one(ENGINE, U1, _ids(svc)["Lives in Chennai"])
    assert "Lives in Chennai" not in [r["text"] for r in svc.service.upkeep.archived(U1)]


def test_a_replayed_forget_me_clears_the_archive_too(env):
    svc, _net = _world({"superseded": ["Lives in Chennai"]})
    svc.service.run_upkeep_once("w", now=_now())
    svc.forgetting.create_marker(tenant_id="tenant-a", end_user_id="user-1", action_kind="erase_all",
                                 content_hash=None, target_ref_hash=None,
                                 cutoff_at=(_now() + timedelta(days=1)).isoformat(), now=_now())
    rbb.replay_forgetting(svc)
    assert svc.service.upkeep.archived(U1) == []


def test_retention_removes_old_archived_cards_too(env, monkeypatch):
    from app.companion.release_b_engines import retention
    svc, _net = _world({"superseded": ["Lives in Chennai"]})
    svc.service.run_upkeep_once("w", now=_now())
    assert svc.service.upkeep.archived(U1)
    monkeypatch.setattr(retention, "compute_effective_retention",
                        lambda eff, policy: type("Keep", (), {"memory_days": 30, "chat_days": None})())
    retention.run_retention(svc, now=_now() + timedelta(days=400))
    assert svc.service.upkeep.archived(U1) == []


def test_a_real_mem0_merge_keeps_the_oldest_date_and_forgetting_it_clears_the_originals(env, monkeypatch):
    monkeypatch.setattr(up, "MERGE_FROM_CARDS", 2)
    svc, _net = _world({"merge": [(["Worried about career", "Asked about career again"], "Often worries about career")]},
                       facts=("Worried about career", "Asked about career again") + LASTING)
    before = {r.text: r.created_at for r in svc.engines[ENGINE].list_records(U1)}
    assert svc.service.run_upkeep_once("w", now=_now()) == "tidied"
    after = {r.text: r for r in svc.engines[ENGINE].list_records(U1)}
    assert set(after) == {"Often worries about career", *LASTING}
    assert up.learnt_at(after["Often worries about career"].created_at) == up.learnt_at(before["Worried about career"])
    merged_id = after["Often worries about career"].record_id
    assert {r["merged_into"] for r in svc.service.upkeep.archived(U1)} == {merged_id}
    svc.service.forget_one(ENGINE, U1, merged_id)
    assert svc.service.upkeep.archived(U1) == []


def test_a_failing_writer_is_retried_at_most_three_times_a_week(env):
    svc, net = _world({"status": 500})
    t0 = _now()
    tries = 0
    for hour in range(0, 24 * 8):
        if svc.service.run_upkeep_once("w", now=t0 + timedelta(hours=hour)) == "failed":
            tries += 1
    assert tries <= up.MAX_FAILURES + 1                       # 3 in the first week, then one more a week later


def test_a_cut_off_writer_answer_is_reported_as_failed(env):
    # What a cut-off JSON answer really looks like through the gateway: broken JSON, refused as unreadable.
    # (Both ways it fails: broken JSON is unreadable, and the gateway's finish_reason marks it truncated.)
    svc, net = _world({"finish": "length", "raw": '{"superseded": [2, '})
    assert svc.service.run_upkeep_once("w", now=_now()) == "failed"
    assert "Lives in Chennai" in _texts(svc)


def test_a_person_whose_save_is_running_is_not_tidied_meanwhile(env):
    svc, net = _world()
    lock = svc.service._owner_lock(U1)
    with lock:
        assert svc.service.run_upkeep_once("w", now=_now()) == "idle" and net.tidy_prompts == []
    assert svc.service.run_upkeep_once("w", now=_now()) == "tidied"


def test_a_cut_off_writer_answer_that_still_parses_is_never_used(env, caplog):
    # 24 Dec: the gateway now passes finish_reason on. A cut-off answer that happens to be valid JSON (the
    # writer stopped right after one item) must fail as writer_truncated, not apply half a plan.
    svc, net = _world({"finish": "length", "superseded": ["Lives in Chennai"]})
    with caplog.at_level("ERROR"):
        assert svc.service.run_upkeep_once("w", now=_now()) == "failed"
    assert "writer_truncated" in caplog.text
    assert "Lives in Chennai" in _texts(svc)
    later = _now() + timedelta(hours=2)   # the retry an hour on reuses the run's key: a replay must stay cut off
    assert svc.service.run_upkeep_once("w", now=later) == "failed"
    assert "Lives in Chennai" in _texts(svc)
