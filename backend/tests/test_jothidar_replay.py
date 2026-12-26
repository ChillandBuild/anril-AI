import json
from dataclasses import replace
from datetime import timedelta
from threading import Barrier, Thread
from uuid import uuid4

import pytest

from app.companion import release_b_pg
from app.companion.jothidar_replay import JothidarReplay, PersonReview, RehearsalTransport, SimulatedReceipt
from app.companion.jothidar_replay_inventory import (
    CUTOFF, DUMMY_ACCOUNTS, ReplayScope, SavedExchange, SourcePerson, build_inventory,
)
from app.companion.jothidar_replay_journal import CAP_MICROINR, ReplayJournal, require_offline_target
from app.companion.release_b_engines.contract import Owner, ProviderCallBlocked, ProviderCallUncertain, WriterReply
from tests.release_b_pg_support import DRAFT_DIR

SCOPE = ReplayScope("astro-tamil", "jothidar")
OWNER = Owner(SCOPE.tenant_id, SCOPE.agent_id, "internal-a", "chat-a")
KEY = b'synthetic-stable-journal-content-key'
REVISION = "read-model-watermark-1"
FLASH_LITE = "google/gemini-3.5-flash-lite"
DAY = timedelta(days=1)


def saved(owner=OWNER, *, number="1", at=CUTOFF, text="எனக்கு மல்லிகை தேநீர் பிடிக்கும்"):
    return SavedExchange(owner, f"u-{number}", f"a-{number}", at, at + timedelta(seconds=1),
                         "Asia/Kolkata", text, True)


def snapshot(rows=None, people=None):
    return build_inventory(
        SCOPE,
        people if people is not None else [SourcePerson(SCOPE.tenant_id, OWNER.user_id, "285470")],
        rows if rows is not None else [saved()],
        through=CUTOFF + 4 * DAY,
        control_revision=REVISION,
    )


def revision():
    return REVISION


@pytest.fixture
def journal(pg_cluster, pg_target):
    name = pg_cluster.databases[-1]
    pg_cluster.apply(name, DRAFT_DIR / "DRAFT_jothidar_replay.sql")
    return ReplayJournal(pg_target, SCOPE, content_key=KEY)


def transport(events, *, missing_receipt=False):
    def respond(role, model, payload):
        events.append((role, model, payload))
        if missing_receipt:
            return None
        if role == "writer":
            output = WriterReply(json.dumps({"memory": [{"text": "likes jasmine tea"}]}), model, 40, 12)
        else:
            output = [1.0] + [0.0] * 767
        return SimulatedReceipt(uuid4(), model, 10, output)

    return RehearsalTransport(lambda role, model, payload: 100, respond)


def test_inventory_limits_use_external_account_component_and_ist_cutoff():
    accounts = sorted(DUMMY_ACCOUNTS) + [
        "29689", "owner-test", "owner-test:foo", "28547~profile", "285470", "real~29689",
        "prior", "forgotten", "paused", "deleted",
    ]
    people = []
    rows = []
    for index, account in enumerate(accounts):
        owner = replace(OWNER, user_id=f"internal-{index}")
        person = SourcePerson(SCOPE.tenant_id, owner.user_id, account)
        at = CUTOFF - DAY if account == "prior" else CUTOFF
        row = saved(owner, number=str(index), at=at)
        if account == "forgotten":
            person = replace(person, forgotten=True)
        elif account == "paused":
            row = replace(row, memory_allowed_when_said=False)
        elif account == "deleted":
            person = replace(person, chat_read_after=CUTOFF)
        people.append(person)
        rows.append(row)
    cross_conv = saved(replace(rows[-6].owner, conversation_id="other-chat"),
                       number="older", at=CUTOFF - DAY)
    result = snapshot([*rows, cross_conv], people)
    assert result.eligible_accounts == result.eligible_profiles == 2
    assert result.earlier_only_accounts == 1
    assert result.reason_counts == {
        "dummy_account": 10, "excluded_app_account": 1, "owner_test": 2, "eligible": 2,
        "before_cutoff": 2, "forgotten_or_erased": 1, "memory_off_when_said": 1, "deletion_boundary": 1,
    }
    assert all(item.exchange.said_on == "2026-12-08" for item in result.items)
    assert all(item.exchange.assistant_text == "" for item in result.items)
    assert all(item.exchange.user_text == saved().user_text for item in result.items)
    assert saved().user_text not in repr(result)


def test_inventory_key_stability_and_identity_validation():
    first = snapshot().items[0]
    changed_reply_id = snapshot([replace(saved(), assistant_message_id="reply-relinked")]).items[0]
    assert first.source_id == changed_reply_id.source_id
    assert first.source_id != snapshot([saved(number="another")]).items[0].source_id
    with pytest.raises(ValueError, match="outside"):
        snapshot([saved(replace(OWNER, agent_id="other"))])
    with pytest.raises(ValueError, match="Same-time"):
        snapshot([saved(), saved(number="2")])
    with pytest.raises(ValueError, match="repeated source"):
        snapshot([saved(), saved()])
    with pytest.raises(ValueError, match="offset"):
        snapshot([replace(saved(), user_at=CUTOFF.replace(tzinfo=None))])


def test_native_replay_resume_audit_and_no_more_calls(journal):
    events = []
    source = snapshot([saved(number="2", at=CUTOFF + DAY), saved()])
    engine = JothidarReplay(journal, transport(events), writer_model_id=FLASH_LITE)
    try:
        result = engine.run(source, active_revision=revision, max_exchanges=1)
        assert result["checkpoints"] == {"done": 1}
        writer_event = next(event for event in events if event[0] == "writer")
        prompt = json.dumps(writer_event[2], ensure_ascii=False)
        assert saved().user_text in prompt
        assert "2026-12-08" in prompt
        with pytest.raises(ProviderCallBlocked, match="snapshot_incomplete"):
            engine.audit(source, active_revision=revision, review=lambda *_: None)
    finally:
        engine.close()

    reopened = JothidarReplay(ReplayJournal(journal.target, SCOPE, content_key=KEY), transport(events), writer_model_id=FLASH_LITE)
    try:
        completed = reopened.run(source, active_revision=revision)
        assert completed["checkpoints"] == {"done": 2}
        called = len(events)
        assert called >= 3
        assert reopened.run(source, active_revision=revision)["processed_exchanges"] == 0
        assert len(events) == called
        assert completed["charged"] == 10 * called
        assert {record.text for record in reopened.engine.list_records(OWNER)} == {"likes jasmine tea"}
        assert not reopened.engine.list_records(replace(OWNER, user_id="other-person"))

        def review(owner, items, records):
            assert owner.user_id == OWNER.user_id
            return PersonReview(frozenset(item.source_id for item in items),
                                {record.record_id: "supported" for record in records}, 0)

        report = reopened.audit(source, active_revision=revision, review=review)
        assert report["snapshot_passed"] and report["reviewed_profiles"] == 1
        assert not report["full_quality_verified"] and not report["inventory"]["baseline_matches"]
        assert "passed" not in report
        failing = reopened.audit(source, active_revision=revision,
                                 review=lambda *args: replace(review(*args), missed_facts=1))
        assert not failing["snapshot_passed"]
        with pytest.raises(ValueError, match="cover"):
            reopened.audit(source, active_revision=revision,
                           review=lambda *_: PersonReview(frozenset(), {}, 0))
    finally:
        reopened.close()


def test_removed_turn_and_backdated_delta_stop_before_calls(journal):
    events = []
    source = snapshot([saved(number="newest", at=CUTOFF + DAY)])
    replay = JothidarReplay(journal, transport(events), writer_model_id=FLASH_LITE)
    try:
        replay.run(source, active_revision=revision)
        called = len(events)
        with pytest.raises(ProviderCallBlocked, match="stored_exchange_removed"):
            replay.run(snapshot([]), active_revision=revision)
        new_snapshot = snapshot([saved(number="newest", at=CUTOFF + DAY), saved(number="older")])
        with pytest.raises(ProviderCallBlocked, match="out_of_order_catchup"):
            replay.run(new_snapshot, active_revision=revision)
        assert len(events) == called
    finally:
        replay.close()


@pytest.mark.parametrize("state", ["learned", "not_allowed", "uncertain", "cutoff", "paused", "forgotten"])
def test_queue_boundaries_are_consulted_before_dispatch(journal, state):
    events = []
    replay = JothidarReplay(journal, transport(events), writer_model_id=FLASH_LITE)
    try:
        if state == "cutoff":
            replay.forgetting.create_marker(
                tenant_id=OWNER.tenant_id, end_user_id=OWNER.user_id, action_kind="forget_fact",
                content_hash="unrelated", target_ref_hash="unrelated", cutoff_at=CUTOFF.isoformat(),
                agent_id=OWNER.agent_id,
            )
        elif state == "paused":
            replay.pause.record_pause(*journal.keys, CUTOFF - DAY)
            replay.pause.record_resume(*journal.keys, CUTOFF + DAY)
        elif state == "forgotten":
            replay.forgetting.create_marker(
                tenant_id=OWNER.tenant_id, end_user_id=OWNER.user_id, action_kind="delete_chat_history",
                content_hash=None, target_ref_hash=None, cutoff_at=CUTOFF.isoformat(),
            )
        else:
            replay.jobs.set_turns(*journal.keys, OWNER.user_id, [saved().user_message_id], state)
        with pytest.raises((ProviderCallBlocked, ProviderCallUncertain), match=state):
            replay.run(snapshot(), active_revision=revision)
        assert events == []
        assert not journal.report()["checkpoints"]
    finally:
        replay.close()


def test_missing_receipt_keeps_budget_held_across_restart(journal):
    events = []
    replay = JothidarReplay(journal, transport(events, missing_receipt=True), writer_model_id=FLASH_LITE)
    try:
        report = replay.run(snapshot(), active_revision=revision)
        assert report["unresolved"] == 1 and report["exposure"] == 100
        assert report["checkpoints"] == {"interrupted": 1}
        assert len(events) == 1
    finally:
        replay.close()
    reopened = ReplayJournal(journal.target, SCOPE, content_key=KEY)
    with pytest.raises(ProviderCallUncertain, match="requires_reconciliation"):
        reopened.pending(snapshot())
    reopened.set_paused(True)
    with pytest.raises(ProviderCallUncertain, match="unresolved_charge"):
        reopened.reconcile_completed(snapshot().items[0].source_id, uuid4())


def test_pause_caps_settlement_and_crash_boundary(journal):
    source = snapshot()
    journal.set_paused(True)
    with pytest.raises(ProviderCallBlocked, match="paused"):
        journal.pending(source)
    journal.set_paused(False)
    item = source.items[0]
    assert journal.claim(item)
    journal.reserve(item.source_id, "call-1", "writer", "fixture", CAP_MICROINR)
    receipt = uuid4()
    journal.settle("call-1", 19, receipt)
    journal.settle("call-1", 19, receipt)
    with pytest.raises(ProviderCallBlocked, match="budget_exhausted"):
        journal.reserve(item.source_id, "call-2", "embedding", "fixture", CAP_MICROINR - 18)
    assert journal.report()["remaining_microinr"] == CAP_MICROINR - 19
    reopened = ReplayJournal(journal.target, SCOPE, content_key=KEY)
    with pytest.raises(ProviderCallUncertain, match="requires_reconciliation"):
        reopened.pending(source)
    reopened.set_paused(True)
    reopened.reconcile_completed(item.source_id, uuid4())
    reopened.set_paused(False)
    assert reopened.pending(source) == ()


def test_concurrent_workers_cannot_claim_same_exchange(journal):
    barrier = Barrier(2)
    outcomes = []

    def race():
        worker = ReplayJournal(journal.target, SCOPE, content_key=KEY)
        barrier.wait()
        try:
            outcomes.append(worker.claim(snapshot().items[0]))
        except ProviderCallUncertain:
            outcomes.append("requires_review")

    racers = [Thread(target=race) for _ in range(2)]
    for worker in racers:
        worker.start()
    for worker in racers:
        worker.join(5)
    assert sorted(map(str, outcomes)) == ["1", "requires_review"]


def test_remote_targets_refused_and_journal_is_scope_bound(journal):
    with pytest.raises(ValueError, match="local socket"):
        require_offline_target(release_b_pg.PgTarget("host=example.invalid dbname=other user=postgres"))
    with pytest.raises(ValueError, match="belongs"):
        ReplayJournal(journal.target, ReplayScope(SCOPE.tenant_id, "another-agent"), content_key=KEY)
    with journal.db.tx(tenant="different-tenant") as tx:
        assert tx.execute("SELECT * FROM jothidar_replay").fetchall() == []


def test_crash_after_storage_before_checkpoint_never_enters_writer_again(journal, monkeypatch):
    events = []
    source = snapshot()
    item = source.items[0]
    replay = JothidarReplay(journal, transport(events), writer_model_id=FLASH_LITE)

    def crash(*args, **kwargs):
        raise ConnectionError("fixture crash before checkpoint")

    monkeypatch.setattr(journal, "finish", crash)
    try:
        with pytest.raises(ConnectionError, match="before checkpoint"):
            replay.run(source, active_revision=revision)
    finally:
        replay.close()

    restarted = ReplayJournal(journal.target, SCOPE, content_key=KEY)
    replay = JothidarReplay(restarted, transport(events), writer_model_id=FLASH_LITE)
    try:
        calls = len(events)
        with pytest.raises(ProviderCallUncertain, match="requires_reconciliation"):
            replay.run(source, active_revision=revision)
        records = replay.engine.list_records(OWNER)
        assert len(records) == 1 and records[0].text == "likes jasmine tea"
        restarted.set_paused(True)
        with pytest.raises(ProviderCallBlocked, match="target_changed"):
            replay.retry_verified_unchanged_target(item, uuid4())
        restarted.reconcile_completed(item.source_id, uuid4())
        restarted.set_paused(False)
        assert replay.run(source, active_revision=revision)["processed_exchanges"] == 0
        assert len(events) == calls
        assert replay.engine.list_records(OWNER) == records
    finally:
        replay.close()

def test_edited_content_with_same_ids_and_times_requires_reconciliation(journal):
    item = snapshot().items[0]
    assert journal.claim(item) == 1
    journal.finish(item.source_id, "nothing_to_store")
    edited = snapshot([replace(saved(), user_text="edited source text")])
    assert edited.items[0].source_id == item.source_id
    assert edited.items[0].order == item.order
    with pytest.raises(ProviderCallBlocked, match="source_content_changed"):
        journal.pending(edited)
    with pytest.raises(ProviderCallBlocked, match="source_content_changed"):
        journal.claim(edited.items[0])
    assert journal.report()["writer_calls"] == 0


def test_ambiguous_retry_after_missing_charge_fails_closed(journal):
    source = snapshot()
    replay = JothidarReplay(journal, transport([], missing_receipt=True), writer_model_id=FLASH_LITE)
    try:
        replay.run(source, active_revision=revision)
        journal.set_paused(True)
        with pytest.raises(ProviderCallUncertain, match="unresolved_charge"):
            replay.retry_verified_unchanged_target(source.items[0], uuid4())
    finally:
        replay.close()


def test_mid_exchange_budget_stop_and_verified_retry_preserve_settled_spend(journal):
    source = snapshot()
    events = []
    fake = transport(events)
    capped = RehearsalTransport(
        lambda *_: CAP_MICROINR,
        lambda *args: replace(fake.respond(*args), actual_microinr=CAP_MICROINR - 1),
    )
    replay = JothidarReplay(journal, capped, writer_model_id=FLASH_LITE)
    try:
        report = replay.run(source, active_revision=revision)
        assert report["dispatch_budget_exhausted"]
        assert report["checkpoints"] == {"interrupted": 1}
        assert report["charged"] == CAP_MICROINR - 1 and report["unresolved"] == 0
        assert len(events) == 1
        assert not replay.engine.list_records(OWNER)
        with pytest.raises(ValueError, match="Pause"):
            replay.retry_verified_unchanged_target(source.items[0], uuid4())
        journal.set_paused(True)
        replay.retry_verified_unchanged_target(source.items[0], uuid4())
    finally:
        replay.close()

    reopened = ReplayJournal(journal.target, SCOPE, content_key=KEY)
    reopened.set_paused(False)
    affordable = RehearsalTransport(lambda *_: 1, lambda *args: replace(fake.respond(*args), actual_microinr=0))
    replay = JothidarReplay(reopened, affordable, writer_model_id=FLASH_LITE)
    try:
        report = replay.run(source, active_revision=revision)
        assert report["checkpoints"] == {"done": 1}
        assert report["charged"] == CAP_MICROINR - 1 and report["remaining_microinr"] == 1
        with reopened.db.tx(tenant=SCOPE.tenant_id) as tx:
            keys = [row[0] for row in tx.execute("SELECT call_id FROM jothidar_replay_charges")]
        assert any(key.endswith(":attempt:1") for key in keys)
        assert any(key.endswith(":attempt:2") for key in keys)
        assert len(keys) == len(events)
        assert len(replay.engine.list_records(OWNER)) == 1
    finally:
        replay.close()


def test_offline_target_rejects_indirect_remote_routes(journal, monkeypatch):
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    opts = conninfo_to_dict(journal.target.dsn)
    for override in (
        {"dbname": "postgresql://example.invalid/live"},
        {"host": opts["host"] + ",example.invalid"},
        {"hostaddr": "192.0.2.1"},
    ):
        target = release_b_pg.PgTarget(make_conninfo(**{**opts, **override}))
        with pytest.raises(ValueError, match="local socket"):
            require_offline_target(target)
    monkeypatch.setenv("PGHOSTADDR", "192.0.2.1")
    with pytest.raises(ValueError, match="local socket"):
        require_offline_target(journal.target)


def test_second_exchange_retries_after_a_partial_run_without_touching_the_first(journal):
    """Exchange 1 is saved. Exchange 2 is paid for up to the writer, then stops. The retry adds only exchange 2's
    memory, never re-reads exchange 1, and every earlier charge still counts."""
    source = snapshot([saved(), saved(number="2", at=CUTOFF + DAY, text="நான் சேலத்தில் வசிக்கிறேன்")])
    first, second = source.items
    events, blocked = [], []

    def respond(role, model, payload):
        events.append((role, model, payload))
        if role == "writer":
            fact = "lives in Salem" if second.exchange.user_text in json.dumps(payload[0], ensure_ascii=False) \
                else "likes jasmine tea"
            output = WriterReply(json.dumps({"memory": [{"text": fact}]}), model, 40, 12)
        else:
            output = [0.0, 1.0] + [0.0] * 766 if "Salem" in payload[0] else [1.0] + [0.0] * 767
        return SimulatedReceipt(uuid4(), model, 10, output)

    def estimate(role, _model, payload):
        return CAP_MICROINR if blocked and role == "embedding" and "Salem" in payload[0] else 100

    replay = JothidarReplay(journal, RehearsalTransport(estimate, respond), writer_model_id=FLASH_LITE)
    try:
        assert replay.run(source, active_revision=revision, max_exchanges=1)["checkpoints"] == {"done": 1}
        before = replay.engine.list_records(OWNER)
        assert [r.text for r in before] == ["likes jasmine tea"]
        calls_for_first = len(events)
        blocked.append(True)
        stopped = replay.run(source, active_revision=revision)
        assert stopped["checkpoints"] == {"done": 1, "interrupted": 1}
        assert any(role == "writer" for role, *_ in events[calls_for_first:])       # it had really started
        assert replay.engine.list_records(OWNER) == before
        spent = stopped["charged"]
        assert spent == 10 * len(events) and stopped["unresolved"] == 0
        journal.set_paused(True)
        with pytest.raises(ValueError, match="Pause the active"):                   # only the stopped one
            replay.retry_verified_unchanged_target(first, uuid4())
        replay.retry_verified_unchanged_target(second, uuid4())
    finally:
        replay.close()

    blocked.clear()
    reopened = ReplayJournal(journal.target, SCOPE, content_key=KEY)                # as after a restart
    reopened.set_paused(False)
    replay = JothidarReplay(reopened, RehearsalTransport(estimate, respond), writer_model_id=FLASH_LITE)
    try:
        done = replay.run(source, active_revision=revision)
        assert done["processed_exchanges"] == 1 and done["checkpoints"] == {"done": 2}
        after = replay.engine.list_records(OWNER)
        assert sorted(r.text for r in after) == ["likes jasmine tea", "lives in Salem"]
        assert before[0] in after
        assert done["charged"] == 10 * len(events) > spent
        with reopened.db.tx(tenant=SCOPE.tenant_id) as tx:
            attempts = dict(tx.execute("SELECT exchange_id, attempt FROM jothidar_replay_exchanges").fetchall())
        assert attempts == {first.source_id: 1, second.source_id: 2}
        calls = len(events)
        assert replay.run(source, active_revision=revision)["processed_exchanges"] == 0 and len(events) == calls
    finally:
        replay.close()


def test_an_exchange_that_stored_nothing_cannot_be_marked_complete(journal):
    """25 Dec review: any reference number was accepted, so an unsaved exchange could be skipped for good."""
    events = []
    replay = JothidarReplay(journal, transport(events, missing_receipt=True), writer_model_id=FLASH_LITE)
    item = snapshot().items[0]
    try:
        assert replay.run(snapshot(), active_revision=revision)["stopped"] == "exchange_requires_reconciliation"
        journal.set_paused(True)
        assert journal.settle_unresolved_at_reservation(item.source_id, uuid4()) == 1
        with pytest.raises(ProviderCallBlocked, match="completion_not_stored"):
            journal.reconcile_completed(item.source_id, uuid4())
        assert journal.report()["checkpoints"] == {"interrupted": 1}
    finally:
        replay.close()


def test_a_lost_bill_is_closed_at_its_reservation_and_the_exchange_can_run_again(journal):
    """25 Dec review: a call whose bill was never known blocked the replay for ever."""
    events = []
    item = snapshot().items[0]
    replay = JothidarReplay(journal, transport(events, missing_receipt=True), writer_model_id=FLASH_LITE)
    try:
        replay.run(snapshot(), active_revision=revision)
        with pytest.raises(ValueError, match="Pause"):
            journal.settle_unresolved_at_reservation(item.source_id, uuid4())
        journal.set_paused(True)
        assert journal.settle_unresolved_at_reservation(item.source_id, uuid4()) == 1
        assert journal.settle_unresolved_at_reservation(item.source_id, uuid4()) == 0
        report = journal.report()
        assert report["unresolved"] == 0 and report["exposure"] == 100     # still counted, at the most it could cost
        assert report["remaining_microinr"] == CAP_MICROINR - 100
        replay.transport = transport(events)
        replay.retry_verified_unchanged_target(item, uuid4())
        journal.set_paused(False)
        assert replay.run(snapshot(), active_revision=revision)["processed_exchanges"] == 1
        assert [r.text for r in replay.engine.list_records(OWNER)] == ["likes jasmine tea"]
        assert journal.report()["exposure"] > 100                          # the lost call is never forgotten
    finally:
        replay.close()


def test_a_replaced_worker_cannot_store_its_late_answer(journal):
    """25 Dec review: a stalled worker woke up after its exchange was handed on, and still saved."""
    events, takeover = [], []
    item = snapshot().items[0]
    good = transport(events)
    old = JothidarReplay(journal, good, writer_model_id=FLASH_LITE)

    def hand_over(role, model, payload):
        receipt = good.respond(role, model, payload)
        if role == "writer" and not takeover:
            takeover.append(True)
            journal.set_paused(True)
            other = ReplayJournal(journal.target, SCOPE, content_key=KEY)
            other.settle_unresolved_at_reservation(item.source_id, uuid4())
            new = JothidarReplay(other, good, writer_model_id=FLASH_LITE)
            try:
                new.retry_verified_unchanged_target(item, uuid4())
                other.set_paused(False)
                assert new.run(snapshot(), active_revision=revision)["processed_exchanges"] == 1
            finally:
                new.close()
        return receipt

    old.transport = RehearsalTransport(good.estimate, hand_over)
    try:
        try:
            old.run(snapshot(), active_revision=revision)
        except (ProviderCallBlocked, ProviderCallUncertain, ValueError):
            pass
        assert takeover
        assert [r.text for r in old.engine.list_records(OWNER)] == ["likes jasmine tea"]
        assert journal.report()["checkpoints"] == {"done": 1}
    finally:
        old.close()


# --- the writer is the one picked for Jothidar, not a fixed one -----------------------------------------------

LUNA = "openai/gpt-6-luna"


def test_replay_needs_a_picked_writer(journal):
    with pytest.raises(TypeError):
        JothidarReplay(journal, transport([]))
    for not_a_writer in (None, "", "made/up", "google/gemini-3.1-flash-lite"):
        with pytest.raises(ValueError, match="memory writer"):
            JothidarReplay(journal, transport([]), writer_model_id=not_a_writer)


@pytest.mark.parametrize("writer", [LUNA, "google/gemini-3.5-flash-lite"])
def test_replay_calls_only_the_picked_writer(journal, writer):
    events = []
    engine = JothidarReplay(journal, transport(events), writer_model_id=writer)
    try:
        assert engine.run(snapshot(), active_revision=revision)["checkpoints"] == {"done": 1}
        assert {model for role, model, _ in events if role == "writer"} == {writer}
        assert {record.text for record in engine.engine.list_records(OWNER)} == {"likes jasmine tea"}
    finally:
        engine.close()


def test_a_replay_is_not_continued_with_another_writer(journal):
    source = snapshot([saved(number="2", at=CUTOFF + DAY), saved()])
    first = JothidarReplay(journal, transport([]), writer_model_id=LUNA)
    try:
        first.run(source, active_revision=revision, max_exchanges=1)
    finally:
        first.close()
    events = []
    other = JothidarReplay(journal, transport(events), writer_model_id="google/gemini-3.5-flash-lite")
    try:
        with pytest.raises(ProviderCallBlocked, match="replay_writer_changed"):
            other.run(source, active_revision=revision)
        assert events == []
        assert journal.report()["checkpoints"] == {"done": 1}
    finally:
        other.close()


def test_what_earlier_rehearsals_spent_still_counts_against_the_cap(pg_cluster, pg_target):
    pg_cluster.apply(pg_cluster.databases[-1], DRAFT_DIR / "DRAFT_jothidar_replay.sql")
    fresh = ReplayJournal(pg_target, SCOPE, content_key=KEY, carried_microinr=CAP_MICROINR - 50)
    assert (fresh.report()["exposure"], fresh.report()["carried"]) == (CAP_MICROINR - 50,) * 2
    assert fresh.report()["remaining_microinr"] == 50 and fresh.report()["charged"] == 0
    assert ReplayJournal(pg_target, SCOPE, content_key=KEY).report()["carried"] == CAP_MICROINR - 50
    with pytest.raises(ValueError, match="earlier_spending_does_not_match"):
        ReplayJournal(pg_target, SCOPE, content_key=KEY, carried_microinr=0)
    with pytest.raises(ValueError):
        ReplayJournal(pg_target, SCOPE, content_key=KEY, carried_microinr=-1)
    engine = JothidarReplay(fresh, transport([]), writer_model_id=LUNA)
    try:
        report = engine.run(snapshot(), active_revision=revision)
        assert report["dispatch_budget_exhausted"] and report["exposure"] == CAP_MICROINR - 50      # nothing was sent
        assert report["checkpoints"] == {"interrupted": 1}
    finally:
        engine.close()
