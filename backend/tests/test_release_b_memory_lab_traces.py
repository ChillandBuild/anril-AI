"""A Memory Lab test chat on a Release B agent leaves metadata-only Memory Lab v2 records of the REAL
Mem0 / Ninai steps (their own function names), the writer model and the cost; never the chat text."""
import json

import pytest

from app.companion import memory_lab
from app.companion.memory_lab_v2 import ReleaseBDiagnosticStore
from app.companion.release_b_engines.contract import Exchange, Owner
from tests.test_release_b_startup import NOW, Network, _configure, _start, env  # noqa: F401

PERSON = "owner-test:lab-1"   # the dashboard test chat's people: a Memory Lab "playground" source


@pytest.fixture
def lab(env, monkeypatch):
    monkeypatch.setenv("MEMORY_LAB_EVENTS", "1")
    monkeypatch.setenv("MEMORY_LAB_V2", "1")
    monkeypatch.setenv("MEMORY_LAB_EVENT_KEY", "k" * 40)
    monkeypatch.setenv("MEMORY_LAB_TENANTS", json.dumps({"tenant-a": "postgresql://lab.invalid/none"}))
    store = ReleaseBDiagnosticStore()
    memory_lab.set_release_b_store_for_tests(store)
    yield store
    memory_lab.set_release_b_store_for_tests(None)


@pytest.mark.parametrize("engine, step", [("mem0_oss", "memory_add")])
def test_save_and_look_up_leave_real_engine_traces(lab, engine, step):
    net = Network()
    svc = _start(net)
    _configure(svc, engine)
    owner = Owner("tenant-a", "agent-1", PERSON, "conv-lab")
    eff = svc.config_store.resolve_effective("tenant-a", "agent-1")
    with memory_lab.chat("tenant-a", PERSON):               # the chat turn: queue the exchange
        ex = Exchange("lab-msg-1", "FACT[Prefers filter coffee without sugar]", "Noted.", NOW,
                      "Asia/Kolkata", "2026-12-23")
        assert svc.service.record(eff, owner, ex, flush_now=True) == "queued"
    assert svc.service.run_once("w-lab").status == "stored"   # the worker runs later, outside the chat
    with memory_lab.chat("tenant-a", PERSON):
        got = svc.service.retrieve(eff, owner, "How do I take my coffee?", now=NOW, turn_key="t-lab")
    assert "filter coffee" in got.context_text

    rows = lab.list_diagnostics(tenant_id="tenant-a", engine=engine)
    raw = json.dumps(rows)
    assert "filter coffee" not in raw and "Prefers" not in raw     # metadata only, never chat text
    records = [r["record"] if "record" in r else r for r in rows]
    blob = json.dumps(records)
    assert step in blob                                             # the engine's own step names
    assert {"playground"} == {rec.get("source") for rec in records if isinstance(rec, dict) and rec.get("source")}
    stages = blob.count('"extraction"'), blob.count('"retrieval"')
    assert all(n > 0 for n in stages)                               # a save record and a look-up record


def test_requested_and_actual_writer_are_reported_separately(lab):
    net = Network()
    svc = _start(net)
    _configure(svc, "mem0_oss")
    owner = Owner("tenant-a", "agent-1", PERSON, "conv-lab")
    eff = svc.config_store.resolve_effective("tenant-a", "agent-1")
    with memory_lab.chat("tenant-a", PERSON):
        svc.service.record(eff, owner, Exchange("lab-3", "FACT[Likes jasmine tea]", "Noted.", NOW,
                                                "Asia/Kolkata", "2026-12-23"), flush_now=True)
    svc.service.run_once("w-lab")
    [row] = lab.list_diagnostics(tenant_id="tenant-a", engine="mem0_oss")
    assert row["record"]["requested_model"] == eff.writer_model_id      # from the saved settings
    sent = {r["body"]["model"] for r in net.requests if ":embedContent" not in r["url"]}
    assert row["record"]["actual_model"] in sent                         # from what was actually sent
    assert (row.get("metadata") or {}).get("queue_status") == "completed"
