"""Listing a person's memories is paged: nothing is cut off and nothing leaks across scopes."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.companion.memory_v3 import mem0_native
from app.companion.release_b_engines.contract import Owner
from tests.test_mem0_live_migration_importer import _hash_embed, _open_engine

PAGE = 7
ME = Owner("tenant-alpha", "agent-primary", "person-1")
OTHERS = (
    Owner("tenant-alpha", "agent-primary", "person-2"),
    Owner("tenant-alpha", "agent-secondary", "person-1"),
    Owner("tenant-beta", "agent-primary", "person-1"),
)


@pytest.fixture
def engine(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(mem0_native, "_LIST_PAGE_SIZE", PAGE, raising=False)
    built = _open_engine(tmp_path)
    native = built._runtime.engine
    # Offline embedder: the release engine's own one needs a metered operation.
    native._memory.embedding_model.embed = lambda text, *a, **k: _hash_embed(text)
    yield built
    native.close()


def _seed(engine, owner: Owner, count: int, *, tag: str, expiry: str | None = None) -> set[str]:
    native, scope = engine._runtime.engine, engine._identity(owner).to_scope()
    ids = set()
    for n in range(count):
        done = native.import_fact(scope, f"{tag} fact number {n}", source_record_id=f"{tag}-{n}",
                                  migration_id="mig-1", expiration_date=expiry)
        ids.add(str(done["id"]))
    return ids


def _scope(engine, owner: Owner = ME):
    return engine._identity(owner).to_scope()


def test_listing_pages_through_every_record(engine, monkeypatch):
    mine = _seed(engine, ME, 30, tag="mine")
    for n, other in enumerate(OTHERS):
        _seed(engine, other, 3, tag=f"other{n}")

    memory = engine._runtime.engine._memory
    client, asked = memory.vector_store.client, []
    real_scroll = client.scroll

    def scroll(*args, **kwargs):
        asked.append(kwargs["limit"])
        return real_scroll(*args, **kwargs)

    def unpaged(*args, **kwargs):
        raise AssertionError("Memory.get_all is one unpaged request")

    monkeypatch.setattr(client, "scroll", scroll)
    monkeypatch.setattr(memory, "get_all", unpaged)

    listed = engine.list_records(ME)

    assert {row.record_id for row in listed} == mine and len(listed) == 30
    assert all(row.text.startswith("mine ") and row.created_at for row in listed)
    assert len(asked) >= 5 and max(asked) <= PAGE


def test_every_owner_sees_only_their_own(engine):
    seeded = {owner: _seed(engine, owner, 9, tag=f"o{n}") for n, owner in enumerate((ME, *OTHERS))}
    for owner, ids in seeded.items():
        assert {row.record_id for row in engine.list_records(owner)} == ids


def test_person_with_no_records_gets_an_empty_list(engine):
    _seed(engine, OTHERS[0], 3, tag="other")
    assert engine.list_records(ME) == []
    assert engine._runtime.engine.get_all(_scope(engine)) == []


def test_shape_and_expiry_match_mem0_get_all(engine):
    _seed(engine, ME, 3, tag="live")
    _seed(engine, ME, 2, tag="past", expiry="2020-01-10")
    _seed(engine, ME, 2, tag="future", expiry="2099-01-10")
    native, scope = engine._runtime.engine, _scope(engine)
    filters = {"user_id": mem0_native._mem0_user_key(scope), "agent_id": scope.agent_id}
    upstream = native._memory.get_all(filters=filters, top_k=1000, show_expired=False)["results"]

    listed = native.get_all(scope)

    assert listed == upstream and len(listed) == 5


def test_explicit_limit_counts_live_records_across_pages(engine):
    _seed(engine, ME, 20, tag="past", expiry="2020-01-10")
    live = _seed(engine, ME, 10, tag="live")
    native, scope = engine._runtime.engine, _scope(engine)

    assert len(native.get_all(scope, limit=4)) == 4
    assert {row["id"] for row in native.get_all(scope, limit=1000)} == live
    assert native.get_all(scope, limit=0) == []
    with pytest.raises(ValueError):
        native.get_all(scope, limit=-1)


def test_the_common_adapter_lists_and_exports_everyone_by_default():
    """list_memories/export_memories used to stop at 1000 without saying so; now they ask for all."""
    from app.companion.memory_v3.native_adapter import Mem0NativeCommonAdapter
    from app.companion.memory_v3.contracts import Scope

    class _Engine:
        def __init__(self):
            self.limits = []

        def get_all(self, scope, *, limit=None):
            self.limits.append(limit)
            return [{"id": f"m{i}", "memory": f"fact {i}", "metadata": {}} for i in range(1205)]

    eng = _Engine()
    adapter = Mem0NativeCommonAdapter(eng)
    scope = Scope(tenant_id="t", user_id="u", profile_id="u", agent_id="a")
    assert len(adapter.list_memories(scope)) == 1205
    assert adapter.export_memories(scope)["count"] == 1205
    assert eng.limits == [None, None]
