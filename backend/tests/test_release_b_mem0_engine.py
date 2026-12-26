"""Release B on the real mem0 package. Only ProviderCalls is fake, so this proves plumbing, not extraction."""
import json
import os
import re
from dataclasses import replace
import tempfile
from datetime import datetime, timezone

import pytest

os.environ["MEM0_TELEMETRY"] = "false"   # before mem0 is first imported
os.environ.setdefault("MEM0_DIR", tempfile.mkdtemp(prefix="anril-mem0-test-"))
pytest.importorskip("mem0")

from app.companion.memory_v3.mem0_native import NativeEmbedderBridge
from app.companion.memory_v3.mem0_storage import StorageConfigError

from app.companion.release_b_engines.contract import (Exchange, MemoryEngine, Owner, ProviderCallUncertain,
                                                      WriterSelection)
from app.companion.release_b_engines.mem0_engine import Mem0ReleaseBEngine
from tests.release_b_engine_fakes import FakeProviderCalls

OWNER = Owner("tenant-a", "agent-a", "user-a", "conv-1")
WRITER = WriterSelection(mode="single", single_model_id="vendor/selected-writer")
NOW = datetime(2026, 3, 5, 10, 0, tzinfo=timezone.utc)


def exchange(number, fact, said="2024-02-29"):
    return Exchange(f"ex-{number}", f"FACT[{fact}]", "Noted.", NOW, "Asia/Kolkata", said)


def scripted(messages, model_id, role):
    """One memory per FACT[...] in the new messages; history sections are ignored."""
    prompt = messages[-1]["content"].split("## New Messages")[-1].split("## Observation Date")[0]
    return json.dumps({"memory": [{"text": fact} for fact in re.findall(r"FACT\[([^\]]+)\]", prompt)]})


def calls_(**kwargs):
    return FakeProviderCalls(scripted, **kwargs)


@pytest.fixture(autouse=True)
def local_env(monkeypatch):
    for name in ("RENDER", "ANRIL_ENV", "ENVIRONMENT"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(params=["local", "postgres"])
def engine(request, tmp_path):
    """Every engine test runs on embedded Qdrant + history.db and on Release B's Postgres storage."""
    if request.param == "local":
        engine = Mem0ReleaseBEngine.open_local(tmp_path)
    else:
        target = request.getfixturevalue("pg_target")
        engine = Mem0ReleaseBEngine.open_production(target)
    yield engine
    engine.close()


def save(engine, owner, number, fact, calls=None, **kwargs):
    return engine.save_exchanges(owner, [exchange(number, fact, **kwargs)], writer=WRITER, calls=calls or calls_())


def texts(engine, owner):
    return sorted(r.text for r in engine.list_records(owner))


def test_saved_preference_is_recalled_in_a_later_session(engine, monkeypatch):
    from mem0.memory.main import Memory

    hits = []
    for name in ("add", "search"):
        real = getattr(Memory, name)

        def spy(self, *args, _real=real, _name=name, **kwargs):
            hits.append(_name)
            return _real(self, *args, **kwargs)

        monkeypatch.setattr(Memory, name, spy)

    assert isinstance(engine, MemoryEngine)
    outcome = save(engine, OWNER, 1, "Likes filter coffee without sugar")
    assert (outcome.status, len(outcome.stored_ids), outcome.llm_calls) == ("stored", 1, 1)
    assert outcome.writers_ran == ["single"] and "mem0.Memory.add" in outcome.native_trace
    later = replace(OWNER, conversation_id="conv-2")
    found = engine.retrieve(later, "what coffee does this person like", calls=calls_(), now=NOW)
    assert [(i.record_id, i.text) for i in found.items] == [(outcome.stored_ids[0], "Likes filter coffee without sugar")]
    assert found.items[0].score is not None and "filter coffee" in found.context_text and found.embed_calls >= 1
    assert [r.record_id for r in engine.list_records(later)] == outcome.stored_ids
    assert "add" in hits and "search" in hits


def test_selected_writer_and_every_paid_call_go_through_provider_calls(engine):
    calls = calls_()
    batch = [exchange(1, "Has a dog named Bruno"), exchange(2, "Works night shifts")]
    outcome = engine.save_exchanges(OWNER, batch, writer=WRITER, calls=calls)
    assert [w["model_id"] for w in calls.writes] == ["vendor/selected-writer"] * 2
    assert [w["key"] for w in calls.writes] == ["ex-1:w:1", "ex-2:w:1"]
    assert all(w["json_mode"] and w["max_output_tokens"] == 1000 for w in calls.writes)
    assert (outcome.llm_calls, outcome.embed_calls) == (len(calls.writes), len(calls.embeds))
    assert len(set(calls.keys)) == len(calls.keys)
    assert all(re.fullmatch(r"ex-[12]:[we]:\d+", key) for key in calls.keys)
    assert {e["kind"] for e in calls.embeds} == {"query", "document"}

    first, second = calls_(), calls_()
    engine.retrieve(OWNER, "dog", calls=first, now=NOW)
    engine.retrieve(OWNER, "dog", calls=second, now=NOW)
    assert first.keys == second.keys and first.keys[0].endswith(":e:1") and not first.writes


def test_a_redelivered_exchange_is_not_paid_for_twice(engine):
    save(engine, OWNER, 1, "Plays chess")
    again = calls_()
    outcome = save(engine, OWNER, 1, "Plays chess", calls=again)
    assert (outcome.status, outcome.code, again.keys) == ("nothing_to_store", "deduplicated", [])


def test_memory_survives_a_restart(tmp_path):
    first = Mem0ReleaseBEngine.open_local(tmp_path)
    stored = save(first, OWNER, 1, "Allergic to peanuts").stored_ids
    first.close()
    second = Mem0ReleaseBEngine.open_local(tmp_path)
    try:
        found = second.retrieve(OWNER, "peanuts allergy", calls=calls_(), now=NOW)
        assert [i.record_id for i in found.items] == stored
    finally:
        second.close()


def test_forgetting_is_verified_and_stays_inside_one_owner(engine):
    other_agent = replace(OWNER, agent_id="agent-b")
    other_tenant = replace(OWNER, tenant_id="tenant-b")
    ids = [save(engine, OWNER, n, fact).stored_ids[0] for n, fact in enumerate(("Likes tea", "Owns a bike"), 1)]
    agent_id = save(engine, other_agent, 3, "Studies French").stored_ids[0]
    tenant_id = save(engine, other_tenant, 4, "Lives in Madurai").stored_ids[0]

    assert texts(engine, OWNER) == ["Likes tea", "Owns a bike"]
    found = engine.retrieve(OWNER, "French Madurai tea", calls=calls_(), now=NOW)
    assert {i.record_id for i in found.items} == set(ids)
    assert not engine.forget_one(OWNER, tenant_id) and not engine.forget_one(OWNER, agent_id)
    assert not engine.verify_absent(OWNER, [tenant_id])

    assert engine.forget_one(OWNER, ids[0]) and engine.verify_absent(OWNER, [ids[0]])
    assert not engine.verify_absent(OWNER, [ids[1]])
    assert engine.forget_all(OWNER) == 1 and engine.verify_absent(OWNER, ids)
    assert texts(engine, other_agent) == ["Studies French"] and texts(engine, other_tenant) == ["Lives in Madurai"]

    save(engine, OWNER, 5, "Likes rain")
    assert engine.forget_all(OWNER, all_agents=True) == 2
    assert texts(engine, OWNER) == [] == texts(engine, other_agent)
    assert texts(engine, other_tenant) == ["Lives in Madurai"]


def test_a_blocked_budget_stores_nothing(engine):
    calls = calls_(block="budget_exhausted")
    outcome = engine.save_exchanges(OWNER, [exchange(1, "Secret"), exchange(2, "Other")], writer=WRITER, calls=calls)
    assert (outcome.status, outcome.code) == ("blocked", "budget_exhausted")
    assert outcome.writers_ran == []
    assert outcome.stored_ids == [] and calls.keys == [] and engine.list_records(OWNER) == []
    with pytest.raises(Exception) as raised:
        engine.retrieve(OWNER, "secret", calls=calls, now=NOW)
    assert raised.value.code == "budget_exhausted"


@pytest.mark.parametrize("fails_on", ["write", "embed_after_write"])
def test_an_unconfirmed_charge_is_reported_and_nothing_more_is_sent(engine, fails_on):
    class Unsure(FakeProviderCalls):
        attempts = 0

        def write(self, *args, **kwargs):
            if fails_on == "write":
                self.attempts += 1
                raise ProviderCallUncertain("charge_unknown")
            return super().write(*args, **kwargs)

        def embed(self, text, **kwargs):
            if fails_on == "embed_after_write" and self.writes:
                self.attempts += 1
                raise ProviderCallUncertain("charge_unknown")
            return super().embed(text, **kwargs)

    calls = Unsure(scripted)
    outcome = save(engine, OWNER, 1, "Keeps bees", calls=calls)
    assert (outcome.status, outcome.code, calls.attempts) == ("uncertain", "charge_unknown", 1)
    assert engine.list_records(OWNER) == []


def test_a_malformed_writer_answer_is_a_failure(engine):
    outcome = save(engine, OWNER, 1, "x", calls=FakeProviderCalls(lambda *_: "not json"))
    assert (outcome.status, outcome.code) == ("failed", "malformed_llm_output")


def test_the_persons_date_reaches_the_writer_prompt(engine):
    calls = calls_()
    save(engine, OWNER, 1, "Started yoga yesterday", calls=calls, said="2019-07-14")
    assert "2019-07-14" in json.dumps(calls.writes[0]["messages"])


def test_expiry_removes_only_older_records(engine):
    save(engine, OWNER, 1, "Old fact about gardening")
    cutoff = datetime.now(timezone.utc)
    newer = save(engine, OWNER, 2, "New fact about swimming").stored_ids
    assert engine.expire_before(OWNER, cutoff) == 1
    assert [r.record_id for r in engine.list_records(OWNER)] == newer


@pytest.mark.parametrize("name,value", [("RENDER", "1"), ("ENVIRONMENT", "Production"), ("ANRIL_ENV", "production")])
def test_local_storage_is_refused_in_production(tmp_path, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(RuntimeError):
        Mem0ReleaseBEngine.open_local(tmp_path)
    assert list(tmp_path.iterdir()) == []


@pytest.fixture
def dedicated_env(tmp_path, monkeypatch):
    """Staging settings with only the Qdrant server replaced, by a disk client."""
    from mem0.vector_stores import qdrant
    from qdrant_client import QdrantClient

    clients = []

    def connect(**kwargs):
        # Each collection gets its own disk "service": the embedded client cannot be opened twice.
        clients.append(kwargs["url"])
        return QdrantClient(path=str(tmp_path / f"service-{len(clients)}"))

    monkeypatch.setattr(qdrant, "QdrantClient", connect)
    monkeypatch.setenv("MEM0_STORAGE_ENV", "staging")
    monkeypatch.setenv("MEM0_HISTORY_ROOT", str(tmp_path))
    monkeypatch.setenv("MEM0_QDRANT_URL", "https://test.invalid:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "synthetic-key")
    return tmp_path


def test_production_opener_runs_beside_the_legacy_host(dedicated_env):
    from app.companion.memory_v3.mem0_storage import open_dedicated_engine

    def unused(*_args, **_kwargs):
        raise AssertionError("not called")

    legacy = open_dedicated_engine(environment="staging", embedder=NativeEmbedderBridge(unused), llm_fn=unused)
    try:
        engine = Mem0ReleaseBEngine.open_production("staging")
        try:
            stored = save(engine, OWNER, 1, "Likes jasmine").stored_ids
            found = engine.retrieve(OWNER, "jasmine", calls=calls_(), now=NOW)
            assert stored and [i.record_id for i in found.items] == stored
            capabilities = engine._runtime.engine.get_capabilities()
            assert capabilities["collection_name"] == "anril_release_b_mem0_staging"
            assert capabilities["storage_dir"] == str(dedicated_env / "release_b" / "staging")
            assert legacy.storage_dir == dedicated_env / "staging"
        finally:
            engine.close()
    finally:
        legacy.close()


@pytest.mark.parametrize("name,value", [("MEM0_STORAGE_ENV", None), ("MEM0_STORAGE_ENV", "production"),
                                        ("MEM0_HISTORY_ROOT", None), ("MEM0_HISTORY_ROOT", "relative/root"),
                                        ("MEM0_QDRANT_URL", None)])
def test_production_opener_refuses_incomplete_storage(dedicated_env, monkeypatch, name, value):
    if value is None:
        monkeypatch.delenv(name)
    else:
        monkeypatch.setenv(name, value)
    with pytest.raises(StorageConfigError):
        Mem0ReleaseBEngine.open_production("staging")


def test_production_opener_refuses_a_symlinked_root(dedicated_env, monkeypatch):
    (dedicated_env / "link").symlink_to(dedicated_env, target_is_directory=True)
    monkeypatch.setenv("MEM0_HISTORY_ROOT", str(dedicated_env / "link"))
    with pytest.raises(StorageConfigError):
        Mem0ReleaseBEngine.open_production("staging")


def test_owner_correction_uses_native_update_and_safe_history(engine, caplog):
    caplog.set_level("INFO", logger="mem0.memory.main")
    save(engine, OWNER, 1, "Lives in Salem")
    rid = engine.list_records(OWNER)[0].record_id
    calls = calls_()
    with pytest.raises(ValueError):
        engine.correct_fact(OWNER, rid, "Stale", "Lives in Madurai", calls=calls)
    assert not calls.embeds
    assert engine.correct_fact(OWNER, rid, "Lives in Salem", "Lives in Madurai", calls=calls) == "Lives in Madurai"
    assert "Lives in Madurai" not in caplog.text
    assert calls.embeds and not calls.writes
    assert [r.text for r in engine.list_records(OWNER)] == ["Lives in Madurai"]
    changes = engine.fact_history(OWNER, rid)
    assert any(c["event"] == "UPDATE" for c in changes)
    assert all(set(c) == {"event", "at"} for c in changes)
    with pytest.raises(ValueError):
        engine.correct_fact(OWNER, rid, "Lives in Salem", "Lives in Coimbatore", calls=calls)
    engine.forget_one(OWNER, rid)
    assert engine.fact_history(OWNER, rid) == []


def test_postgres_correction_history_failure_keeps_original(pg_target, monkeypatch):
    engine = Mem0ReleaseBEngine.open_production(pg_target)
    try:
        save(engine, OWNER, 1, "Lives in Salem")
        rid = engine.list_records(OWNER)[0].record_id

        def fail(*args, **kwargs):
            raise RuntimeError("history unavailable")

        monkeypatch.setattr(engine._runtime.engine._memory.db, "add_history", fail)
        with pytest.raises(RuntimeError, match="history unavailable"):
            engine.correct_fact(OWNER, rid, "Lives in Salem", "Lives in Madurai", calls=calls_())
        assert engine.list_records(OWNER)[0].text == "Lives in Salem"
    finally:
        engine.close()
