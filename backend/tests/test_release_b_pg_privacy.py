"""Nothing about an erased person, or older than a client's limit, may survive in a side copy (Postgres).

Worked example: Meena's Card V1 fact "Has diabetes" is copied into Mem0 by a migration, and Meena has not
chatted since. Deleting the character, deleting the client, "forget me" and the retention limit must all reach
that copy, the migration's own journal, and its encrypted recovery snapshot.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.companion.lifecycle.forgetting import ForgettingStore
from app.companion.migration import live_importer
from app.companion.migration.planner import MemoryRecord
from app.companion.migration.service import MigrationService
from app.companion.migration.source_reader import SourceSnapshot
from app.companion.release_b_engines.contract import Owner
from app.companion.release_b_engines.jobs import JobQueue
from app.companion.release_b_engines.mem0_engine import Mem0ReleaseBEngine
from app.companion.release_b_engines.retention import delete_old_chat, run_retention
from app.companion.release_b_engines.service import MemoryService
from tests.fake_supabase import FakeSupabase
from tests.release_b_pg_support import pg_cluster, pg_target  # noqa: F401  (fixtures)
from tests.test_release_b_pg_mem0 import calls_, save, texts

NOW = datetime(2026, 12, 25, tzinfo=timezone.utc)
T, A = "tenant-a", "agent-a"
MEENA, RAVI = Owner(T, A, "meena"), Owner(T, A, "ravi")
KEY = live_importer.generate_snapshot_key()


class Configs:
    """Just the settings calls these paths make; `memory_days` / `chat_days` are the client's limits."""

    def __init__(self, memory_days=None, chat_days=None, agents=()):
        self.memory_days, self.chat_days, self.agents = memory_days, chat_days or {}, list(agents)

    def list_agent_keys(self):
        return self.agents

    def get_agent_config_internal(self, *_):
        return SimpleNamespace(engine="mem0_oss")

    def get_policy_internal(self, _tenant):
        return None

    def resolve_effective(self, tenant, agent):
        return SimpleNamespace(tenant_id=tenant, agent_id=agent, retention_memory_days=self.memory_days,
                               retention_chat_days=self.chat_days.get((tenant, agent)))

    def delete_agent_config(self, *_):
        return True

    def delete_tenant_configs(self, *_):
        return 1


@pytest.fixture
def engine(pg_target):  # noqa: F811
    engine = Mem0ReleaseBEngine.open_production(pg_target)
    yield engine
    engine.close()


@pytest.fixture
def world(engine, pg_target, monkeypatch):  # noqa: F811
    """The server's memory service with its queue and migration journal on one Postgres, as bootstrap wires it."""
    monkeypatch.setenv(live_importer.SNAPSHOT_KEY_ENV, KEY.decode())
    jobs, migration = JobQueue(pg_target), MigrationService(pg_target)
    svc = MemoryService(engines={"mem0_oss": engine}, jobs=jobs, config_store=Configs(), gateway=None, ledger=None,
                        forgetting=ForgettingStore(pg_target), pause=None)
    svc.erase_copies = migration.erase_copies
    return SimpleNamespace(service=svc, jobs=jobs, migration=migration, engine=engine,
                           engines=svc.engines, config_store=svc.config_store)


def fact(owner: Owner, record_id: str, text: str) -> MemoryRecord:
    return MemoryRecord(record_id=record_id, tenant_id=owner.tenant_id, agent_id=owner.agent_id,
                        client_id=owner.user_id, text=text, observation_at="2026-01-01T00:00:00+00:00")


def migrate(world, migration_id="m1", agent=A, facts=None, register=True):
    """One finished copy of the two people's Card V1 facts, exactly as the live migration runs it."""
    facts = facts or [fact(MEENA, "f-meena", "Has diabetes"), fact(RAVI, "f-ravi", "Lives in Salem")]
    with world.migration._lock, world.migration._tx() as conn:
        conn.execute("INSERT INTO migrations (migration_id, tenant_id, agent_id, source_engine, target_engine, "
                     "target_namespace, status, plan_json, source_summary_json, created_at, updated_at) "
                     "VALUES (?,?,?,'card_v1','mem0_oss','ns','cutover_complete','{}','{}',?,?)",
                     (migration_id, T, agent, NOW.isoformat(), NOW.isoformat()))
    hook = (lambda owner: world.jobs.register_owner(owner, "mem0_oss")) if register else None
    importer = live_importer.LiveMem0Importer(world.engine, checkpoint_path=world.migration.sibling_path("live_import"),
                                              register_owner=hook)
    result = importer.run_import(SourceSnapshot(T, agent, "card_v1", tuple(facts)), migration_id=migration_id,
                                 calls_factory=lambda _o: calls_(), snapshot_in_db=True, snapshot_key=KEY)
    assert sorted(result.imported_now) == sorted(f.record_id for f in facts)
    return importer


def journal_text(pg_target) -> str:  # noqa: F811
    """Everything the migration journal holds, as the database owner reads it."""
    import psycopg
    with psycopg.connect(pg_target.dsn, autocommit=True) as conn:
        conn.execute("SET search_path TO release_b")
        return "\n".join(str(r[0]) for r in conn.execute("SELECT r::text FROM import_records r").fetchall())


def snapshot_people(importer, migration_id="m1") -> set[str] | None:
    raw = importer.checkpoint.load_snapshot(migration_id)
    return None if raw is None else {r["client_id"] for r in
                                     live_importer.open_recovery_snapshot(raw, key=KEY)["records"]}


# ---- people a migration copied, who have never chatted since ----------------------------------------------------

def test_a_copied_person_is_known_to_retention_but_not_to_the_paid_tidy_up(world):
    migrate(world)
    assert {o.user_id for o, _ in world.jobs.owners()} == {"meena", "ravi"}
    assert world.jobs.owners_seen() == []                 # no chat yet: the tidy-up must not spend on them
    world.config_store.memory_days = 1
    world.engine.expire_before = lambda owner, cutoff: 1 if owner.user_id in ("meena", "ravi") else 0
    assert run_retention(world, now=NOW).memories_removed == 2


def test_a_first_chat_makes_a_copied_person_due_for_the_tidy_up_and_a_later_copy_does_not_undo_that(world):
    world.jobs.register_owner(MEENA, "mem0_oss")
    world.jobs.enqueue("e1", MEENA, "mem0_oss", {"user_text": "hi"})
    world.jobs.register_owner(MEENA, "mem0_oss")
    assert [o for o, _e, _t in world.jobs.owners_seen()] == [MEENA]


@pytest.mark.parametrize("known", [True, False], ids=["registered", "copied_by_an_older_release"])
def test_deleting_a_character_reaches_copied_people(world, known):
    migrate(world, register=known)
    elsewhere = Owner(T, "agent-b", "meena")
    save(world.engine, elsewhere, 1, "Likes music")
    assert world.service.erase_agent(T, A) == 2
    assert texts(world.engine, MEENA) == texts(world.engine, RAVI) == []
    assert texts(world.engine, elsewhere) == ["Likes music"]      # another character is untouched


@pytest.mark.parametrize("known", [True, False], ids=["registered", "copied_by_an_older_release"])
def test_deleting_a_client_reaches_copied_people(world, known):
    migrate(world, register=known)
    other = Owner("tenant-b", A, "meena")
    save(world.engine, other, 1, "Likes music")
    assert world.service.erase_tenant(T) == 2
    assert texts(world.engine, MEENA) == texts(world.engine, RAVI) == []
    assert texts(world.engine, other) == ["Likes music"]          # another client is untouched


def test_start_up_registers_people_an_older_release_copied_but_never_brings_back_erased_ones(world):
    migrate(world, register=False)
    assert world.jobs.owners() == []
    world.migration.repair_copies(world.jobs.register_owner)
    assert {o.user_id for o, _ in world.jobs.owners()} == {"meena", "ravi"}
    world.service.erase_agent(T, A)
    world.migration.repair_copies(world.jobs.register_owner)
    assert world.jobs.owners() == []


# ---- the migration's own journal and recovery snapshot ----------------------------------------------------------

def test_the_journal_never_holds_fact_text_and_a_rerun_still_recognises_it(world, pg_target):  # noqa: F811
    importer = migrate(world)
    assert "diabetes" not in journal_text(pg_target) and "salem" not in journal_text(pg_target)
    same = live_importer.LiveDeltaEvent(event_id="d1", event_type="correction", client_id="meena",
                                        source_record_id="f-meena", record=fact(MEENA, "f-meena", "Has  DIABETES"))
    changed = live_importer.LiveDeltaEvent(event_id="d2", event_type="correction", client_id="ravi",
                                           source_record_id="f-ravi", record=fact(RAVI, "f-ravi", "Lives in Erode"))
    before = importer.checkpoint.get_record("m1", "f-meena")["target_mem0_id"]
    importer.reconcile_deltas(tenant_id=T, agent_id=A, migration_id="m1", source_engine="card_v1",
                              delta_events=[same, changed], calls_factory=lambda _o: calls_())
    assert importer.checkpoint.get_record("m1", "f-meena")["target_mem0_id"] == before   # same words, no new copy
    assert texts(world.engine, RAVI) == ["Lives in Erode"] and "erode" not in journal_text(pg_target)


def test_plain_text_left_by_an_older_release_is_hashed_once_and_still_matches(world, pg_target):  # noqa: F811
    importer = migrate(world)
    with importer.checkpoint._tx() as conn:
        conn.execute("UPDATE import_records SET text_norm='has diabetes', error='boom: Has diabetes' "
                     "WHERE source_record_id='f-meena'")
    row = importer.checkpoint.get_record("m1", "f-meena")
    assert live_importer.same_text(row, "Has diabetes") and not live_importer.same_text(row, "Has asthma")
    assert importer.checkpoint.scrub_plain_text() == 1 and importer.checkpoint.scrub_plain_text() == 0
    row = importer.checkpoint.get_record("m1", "f-meena")
    assert "diabetes" not in journal_text(pg_target).lower()
    assert live_importer.same_text(row, "Has diabetes") and not live_importer.same_text(row, "Has asthma")


def test_forget_me_takes_the_person_out_of_the_recovery_snapshot_only(world):
    importer = migrate(world)
    world.service.erase_person(T, "meena")
    assert snapshot_people(importer) == {"ravi"}
    assert importer.checkpoint.get_record("m1", "f-meena")["text_norm"] is None
    assert importer.checkpoint.get_record("m1", "f-ravi")["text_norm"] is not None
    assert texts(world.engine, RAVI) == ["Lives in Salem"]


def test_forget_me_is_not_reported_done_while_the_snapshot_cannot_be_opened(world, monkeypatch):
    importer = migrate(world)
    monkeypatch.setenv(live_importer.SNAPSHOT_KEY_ENV, live_importer.generate_snapshot_key().decode())
    with pytest.raises(Exception):
        world.service.erase_person(T, "meena")
    assert snapshot_people(importer) == {"meena", "ravi"}          # nothing destroyed, and nothing claimed
    monkeypatch.setenv(live_importer.SNAPSHOT_KEY_ENV, KEY.decode())
    world.service.erase_person(T, "meena")
    assert snapshot_people(importer) == {"ravi"}


def test_deleting_one_copied_fact_takes_it_out_of_the_snapshot(world):
    importer = migrate(world)
    copied = world.engine.list_records(MEENA)[0].record_id
    assert world.service.forget_one("mem0_oss", MEENA, copied)
    assert snapshot_people(importer) == {"ravi"}


@pytest.mark.parametrize("whole_client", [False, True])
def test_deleting_a_character_or_client_drops_only_its_own_snapshots(world, whole_client):
    importer = migrate(world)
    migrate(world, "m2", agent="agent-b", facts=[fact(Owner(T, "agent-b", "meena"), "f2", "Likes music")])
    world.service.erase_tenant(T) if whole_client else world.service.erase_agent(T, A)
    assert importer.checkpoint.load_snapshot("m1") is None
    assert snapshot_people(importer, "m2") == (None if whole_client else {"meena"})


def test_a_snapshot_older_than_the_memory_limit_is_dropped(world):
    importer = migrate(world)
    world.migration.expire_snapshots(T, A, NOW - timedelta(days=3650))
    assert snapshot_people(importer) == {"meena", "ravi"}
    world.migration.expire_snapshots(T, A, datetime.now(timezone.utc) + timedelta(days=1))
    assert snapshot_people(importer) is None


# ---- copies of old chat -----------------------------------------------------------------------------------------

def test_old_chat_goes_from_the_search_index_too():
    db, old, new = FakeSupabase(), (NOW - timedelta(days=90)).isoformat(), (NOW - timedelta(days=2)).isoformat()
    db.add("companion_conversations", id="c", tenant_id=T, companion_id=A, end_user_id="p", last_message_at=new)
    for mid, at in (("m-old", old), ("m-new", new)):
        db.add("companion_messages", id=mid, tenant_id=T, companion_id=A, conversation_id="c", created_at=at,
               content="secret")
    chunk = dict(tenant_id=T, companion_id=A, end_user_id="p", text="user: secret")
    db.add("companion_memory_chunks", id="k-old", kind="messages", source_key="m-old", **chunk)
    db.add("companion_memory_chunks", id="k-new", kind="messages", source_key="m-new", **chunk)
    db.add("companion_memory_chunks", id="k-diary", kind="diary", source_key="m-old", **chunk)
    db.add("companion_memory_chunks", id="k-other", kind="messages", source_key="m-old",
           **{**chunk, "companion_id": "agent-b"})
    assert delete_old_chat(db, T, A, NOW - timedelta(days=30), now=NOW) == 1
    assert {c["id"] for c in db.rows("companion_memory_chunks")} == {"k-new", "k-diary", "k-other"}


def test_mem0s_own_last_messages_follow_the_chat_limit(world, pg_target):  # noqa: F811
    import psycopg
    others = [Owner(T, "agent-b", "meena"), Owner("tenant-b", A, "meena")]
    for number, owner in enumerate([MEENA, *others], 1):
        save(world.engine, owner, number, "Likes music")
    with psycopg.connect(pg_target.dsn, autocommit=True) as conn:
        def rows():
            return dict(conn.execute("SELECT o.session_scope, count(*) FROM release_b.mem0_messages m JOIN "
                                     "release_b.mem0_session_owners o USING (session_scope) GROUP BY 1").fetchall())
        assert len(rows()) == 3
        conn.execute("UPDATE release_b.mem0_messages SET created_at = %s", ((NOW - timedelta(days=90)).isoformat(),))
        run_retention(world, now=NOW)
        assert len(rows()) == 3                                    # no chat limit saved: Mem0 keeps its window
        world.config_store.chat_days, world.config_store.agents = {(T, A): 30}, [(T, A)]
        run_retention(world, now=NOW)
        assert len(rows()) == 2
    assert texts(world.engine, MEENA) == ["Likes music"]           # the memory itself has its own limit


def test_each_clients_queue_text_follows_its_own_shortest_chat_limit(world):
    owners = {t: Owner(t, A, "p") for t in ("short", "long", "none")}
    aged = (NOW - timedelta(days=10)).timestamp()
    for tenant, owner in owners.items():
        world.jobs.enqueue(f"e-{tenant}", owner, "mem0_oss", {"user_text": "hi"})
    with world.jobs._tx() as conn:
        conn.execute("UPDATE rb_jobs SET state='done', updated_at=?", (aged,))
    world.config_store.chat_days = {("short", A): 7, ("long", A): 20}
    world.config_store.agents = list(world.config_store.chat_days)
    assert run_retention(world, now=NOW).queue_rows_removed == 1
    assert [world.jobs.counts(t) for t in owners] == [{}, {"done": 1}, {"done": 1}]
    assert run_retention(world, now=NOW + timedelta(days=25)).queue_rows_removed == 2   # 30 days at the very most
