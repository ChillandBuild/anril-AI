"""Growing-memory upkeep for Release B (24 Dec plan, three layers): Mem0 only adds cards, so our own small
store keeps "hide after" dates and an archive, recall skips expired cards, and a weekly tidy-up (one writer
call per person) reads event dates, retires cards a newer card contradicts, and merges repeats for people
with many cards. Archived cards are kept, except that every forget and erase path clears them too.

Offline: the writer is scripted (FakeProviderCalls), so these prove plumbing and safety rules, never how
well a real model tidies."""
import json
from datetime import date, datetime, timedelta, timezone

import pytest
from zoneinfo import ZoneInfo

from app.companion.lifecycle.forgetting import hash_content
from app.companion.release_b_engines.contract import Owner, RecordView
from app.companion.release_b_engines import upkeep as up
from tests.release_b_engine_fakes import FakeProviderCalls

O = Owner("t1", "agent-a", "u1")
O2 = Owner("t1", "agent-b", "u1")
OTHER = Owner("t1", "agent-a", "u2")
TODAY = date(2026, 12, 24)
UTC = ZoneInfo("UTC")
IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 24, 6, 0, tzinfo=timezone.utc)


def _at(day):
    """Noon UTC on that day, as a moment to check expiry against."""
    return datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc) + timedelta(hours=12)


@pytest.fixture
def store(tmp_path):
    s = up.UpkeepStore(tmp_path / "upkeep.sqlite3")
    yield s
    s.close()


def _card(rid, text, at="2026-11-01T10:00:00+00:00"):
    return RecordView(record_id=rid, text=text, created_at=at)


# --- the store ---------------------------------------------------------------------------------------------

def test_a_card_is_hidden_only_after_its_date(store):
    store.set_expiry(O, {"m1": "2026-12-23", "m2": "2026-12-24", "m3": "2027-01-10"}, UTC)
    assert store.expired_ids(O, _at(TODAY)) == {"m1"}
    assert store.expired_ids(O, _at(date(2027, 1, 11))) == {"m1", "m2", "m3"}
    assert store.expired_ids(OTHER, _at(date(2030, 1, 1))) == set()     # another person's dates never leak


def test_a_date_ends_at_midnight_in_the_persons_zone(store):
    store.set_expiry(O, {"exam": "2026-12-24"}, IST)
    assert store.expired_ids(O, datetime(2026, 12, 24, 18, 0, tzinfo=timezone.utc)) == set()   # 23:30 IST
    assert store.expired_ids(O, datetime(2026, 12, 24, 18, 31, tzinfo=timezone.utc)) == {"exam"}  # 00:01 IST


def test_dates_of_cards_no_longer_there_are_pruned(store):
    store.set_expiry(O, {"a": "2027-01-01", "b": "2027-01-01"}, UTC)
    assert store.prune(O, {"a"}) == 1
    assert store.expired_ids(O, _at(date(2027, 2, 1))) == {"a"}


def test_archiving_keeps_the_text_and_clears_its_date(store):
    store.set_expiry(O, {"m1": "2026-12-01"}, UTC)
    store.archive(O, [_card("m1", "Exam on 10 March")], reason="expired", run_id="r1", now=1000.0)
    assert store.expired_ids(O, _at(TODAY)) == set()
    [row] = store.archived(O)
    assert (row["record_id"], row["text"], row["reason"], row["run_id"]) == ("m1", "Exam on 10 March", "expired", "r1")


def test_forgetting_a_fact_removes_its_archived_copies_for_every_agent(store):
    store.archive(O, [_card("m1", "Lives in Chennai")], reason="superseded", run_id="r1", now=1.0)
    store.archive(O2, [_card("m9", "Lives in Chennai")], reason="merged", run_id="r2", now=1.0)
    store.archive(O, [_card("m2", "Has a dog")], reason="merged", run_id="r1", now=1.0)
    assert store.forget_text("t1", "u1", hash_content("Lives in Chennai")) == 2
    assert [r["text"] for r in store.archived(O)] == ["Has a dog"] and store.archived(O2) == []


def test_erase_paths_clear_archive_and_dates(store):
    for owner in (O, O2, OTHER):
        store.archive(owner, [_card("a-" + owner.agent_id, "x")], reason="merged", run_id="r", now=1.0)
        store.set_expiry(owner, {"d-" + owner.agent_id: "2026-01-01"}, UTC)
        store.mark_run(owner, 5.0)
    assert store.erase("t1", agent_id="agent-b") == 2                 # a deleted character: archive + date
    assert store.archived(O2) == [] and store.expired_ids(O2, _at(TODAY)) == set() and store.last_run(O2) is None
    assert store.erase("t1", user_id="u1") == 2                       # forget-me for one person
    assert store.archived(O) == [] and store.archived(OTHER) != []
    assert store.erase("t1") == 2                                     # a deleted client
    assert store.archived(OTHER) == [] and store.expired_ids(OTHER, _at(date(2030, 1, 1))) == set()


def test_an_erase_replayed_with_a_cutoff_keeps_what_was_learnt_later(store):
    store.archive(O, [_card("old", "said before", "2026-10-01T00:00:00+00:00"),
                      _card("new", "said after", "2026-12-20T00:00:00+00:00"),
                      RecordView(record_id="unknown", text="no date", created_at=None)],
                  reason="merged", run_id="r", now=1.0)
    store.erase("t1", user_id="u1", learned_before="2026-12-01T00:00:00+00:00")
    assert [r["record_id"] for r in store.archived(O)] == ["new"]     # an unknown date counts as old


def test_cutoffs_compare_real_times_not_strings(store):
    # Mem0 stamps US/Pacific: 2026-12-01T20:00-08:00 is 2026-12-02T04:00 UTC, after a 02:00 UTC cutoff.
    store.archive(O, [_card("late", "x", "2026-12-01T20:00:00-08:00"), _card("early", "y", "2026-12-01T17:00:00-08:00")],
                  reason="merged", run_id="r", now=1.0)
    store.erase("t1", user_id="u1", learned_before="2026-12-02T02:00:00+00:00")
    assert [r["record_id"] for r in store.archived(O)] == ["late"]


def test_retention_and_id_markers_reach_the_archive(store):
    from app.companion.lifecycle.forgetting import hash_ref
    store.archive(O, [_card("old", "a", "2025-01-01T00:00:00+00:00"), _card("new", "b", "2026-12-20T00:00:00+00:00"),
                      _card("named", "c", "2026-12-21T00:00:00+00:00")], reason="merged", run_id="r", now=1.0)
    assert store.expire_before(O, datetime(2026, 1, 1, tzinfo=timezone.utc)) == 1
    assert store.forget_refs("t1", "u1", {hash_ref("named")}) == 1
    assert [r["record_id"] for r in store.archived(O)] == ["new"]


def test_a_forget_landing_during_the_run_wins_over_the_archive(store):
    cards = [_card("m1", "Lives in Chennai"), _card("m2", "Has a dog")]
    store.archive(O, cards, reason="superseded", run_id="r", now=1.0)
    assert store.unarchive_blocked(O, cards, lambda text, when: text == "Lives in Chennai") == 1
    assert [r["text"] for r in store.archived(O)] == ["Has a dog"]


def test_run_marks_are_per_person(store):
    store.mark_run(O, 100.0)
    assert store.last_run(O) == 100.0 and store.last_run(OTHER) is None


# --- reading the writer's plan -----------------------------------------------------------------------------

def _plan(obj, n=5, merge=True):
    n = obj.pop("n", n)
    return up.parse_plan(json.dumps(obj), n, TODAY, allow_merge=merge)


def test_a_good_plan_is_read_with_one_based_card_numbers():
    p = _plan({"expire": [{"card": 2, "after": "2027-03-10"}], "superseded": [1], "n": 10,
               "merge": [{"cards": [3, 4], "text": "Often worries about career"}]})
    assert p.expire == {1: "2027-03-10"} and p.superseded == {0} and p.merges == [([2, 3], "Often worries about career")]


def test_numbers_dates_and_texts_out_of_bounds_are_dropped():
    p = _plan({"expire": [{"card": 9, "after": "2027-01-01"}, {"card": 1, "after": "10 March"},
                          {"card": 2, "after": "2099-01-01"}, {"card": 3, "after": "2027-02-30"}],
               "superseded": [0, 6, "2"],
               "merge": [{"cards": [1], "text": "one card is not a merge"}, {"cards": [1, 2], "text": ""},
                         {"cards": [1, 2], "text": "x" * (up.MAX_MERGED_CHARS + 1)}]})
    assert p.expire == {} and p.superseded == set() and p.merges == []


def test_a_card_is_used_by_one_action_only():
    p = _plan({"n": 10, "superseded": [1, 2], "merge": [{"cards": [1, 3], "text": "A"}, {"cards": [3, 4], "text": "B"}],
               "expire": [{"card": 3, "after": "2027-01-01"}, {"card": 5, "after": "2027-01-01"}]})
    assert p.merges == [([0, 2], "A")]           # the second merge reuses card 3: dropped
    assert p.superseded == {1}                   # card 1 is merged, so it is not also retired
    assert p.expire == {4: "2027-01-01"}         # a merged card gets no date of its own


def test_merges_are_ignored_for_a_small_memory():
    p = _plan({"merge": [{"cards": [1, 2], "text": "A"}]}, merge=False)
    assert p.merges == []


def test_a_plan_that_would_remove_most_cards_removes_none():
    p = _plan({"superseded": [1, 2, 3, 4], "expire": [{"card": 5, "after": "2027-01-01"}]})
    assert p.superseded == set() and p.merges == [] and p.expire == {}


@pytest.mark.parametrize("raw", ["", "not json", "[]", '{"expire": "x", "superseded": {}, "merge": 3}'])
def test_an_unreadable_plan_changes_nothing(raw):
    p = up.parse_plan(raw, 5, TODAY, allow_merge=True)
    assert (p.expire, p.superseded, p.merges) == ({}, set(), [])


def _text(messages):
    return "\n".join(m["content"] for m in messages)


def test_the_prompt_numbers_cards_with_their_dates_and_offers_merges_only_when_allowed():
    cards = [_card("m1", "Exam on 10 March", "2026-03-02T09:00:00+00:00"), _card("m2", "Lives in Chennai")]
    with_merge = _text(up.build_messages(cards, TODAY, allow_merge=True))
    without = _text(up.build_messages(cards, TODAY, allow_merge=False))
    assert "1. [2026-03-02] Exam on 10 March" in with_merge and "2. [2026-11-01] Lives in Chennai" in with_merge
    assert "2026-12-24" in with_merge and '"merge"' in with_merge and '"merge"' not in without
    assert "m1" not in with_merge                # record ids never go to the model


# --- applying a plan to one person's cards ------------------------------------------------------------------

class _Engine:
    """Stand-in engine: just enough of the Mem0 engine's surface (list, delete, verify, direct import)."""

    def __init__(self, cards):
        self.cards = {c.record_id: c for c in cards}
        self.imported, self.deleted, self.keep_on_delete = [], [], set()

    def list_records(self, owner):
        return list(self.cards.values())

    def forget_one(self, owner, record_id):
        self.deleted.append(record_id)
        if record_id not in self.keep_on_delete:
            self.cards.pop(record_id, None)
        return True

    def verify_absent(self, owner, record_ids):
        return not any(r in self.cards for r in record_ids)

    def import_records(self, owner, records, *, migration_id, calls):
        out = []
        for rec in records:
            rid = "new-" + rec["source_record_id"]
            self.cards[rid] = RecordView(rid, rec["text"], created_at=rec.get("created_at"))
            self.imported.append({**rec, "migration_id": migration_id})
            out.append({"source_record_id": rec["source_record_id"], "id": rid})
        return {"imported": out, "already_imported": [], "failed": []}


CARDS = [_card("m1", "Exam on 10 March", "2026-06-01T00:00:00+00:00"),
         _card("m2", "Lives in Chennai", "2026-07-01T00:00:00+00:00"),
         _card("m3", "Moved to Coimbatore", "2026-08-01T00:00:00+00:00"),
         _card("m4", "Worried about career", "2026-09-01T00:00:00+00:00"),
         _card("m5", "Asked about career again", "2026-09-02T00:00:00+00:00"),   # a day later: may merge
         _card("m6", "Trip to Kashi in May", "2026-11-01T00:00:00+00:00")] + [   # numbered 1-6 by date
    _card(f"k{n}", text, f"2026-12-1{n}T00:00:00+00:00") for n, text in enumerate(
        ["Has a dog", "Likes filter coffee", "Visits the temple on Fridays", "Plays carrom"], 1)]   # 7-10 stay
KEEP = {"k1", "k2", "k3", "k4"}
PLAN = {"expire": [{"card": 1, "after": "2026-03-10"}, {"card": 6, "after": "2027-06-01"}], "superseded": [2],
        "merge": [{"cards": [4, 5], "text": "Often worries about career"}]}


def _tidy(store, engine, plan=PLAN, *, blocked=(), merge=True, calls=None):
    calls = calls or FakeProviderCalls(lambda m, model, role: json.dumps(plan))
    report = up.tidy_cards(engine, O, engine.list_records(O), calls=calls, model_id="gemini-x", upkeep=store,
                           is_blocked=lambda text, when: text in blocked, now=NOW, zone=UTC, run_id="run1",
                           allow_merge=merge)
    return report, calls


def test_tidy_up_expires_retires_and_merges_with_one_writer_call(store):
    engine = _Engine(CARDS)
    report, calls = _tidy(store, engine)
    assert len(calls.writes) == 1 and calls.writes[0]["key"] == "tidy:run1" and calls.writes[0]["json_mode"]
    assert set(engine.cards) == {"m3", "m6", "new-tidy-run1-1"} | KEEP        # Coimbatore stays, Chennai goes
    assert engine.cards["new-tidy-run1-1"].text == "Often worries about career"
    assert store.expired_ids(O, _at(date(2027, 6, 2))) == {"m6"}                  # future event: hidden later
    reasons = {r["record_id"]: r["reason"] for r in store.archived(O)}
    assert reasons == {"m1": "expired", "m2": "superseded", "m4": "merged", "m5": "merged"}
    assert report == {"expired": 1, "dated": 1, "superseded": 1, "merged": 1, "archived": 4, "skipped": 0,
                      "merge_failed": 0}


def test_the_archive_is_written_before_anything_is_deleted(store):
    engine, seen = _Engine(CARDS), []
    real = engine.forget_one
    engine.forget_one = lambda owner, rid: (seen.append({r["record_id"] for r in store.archived(O)}), real(owner, rid))[1]
    _tidy(store, engine)
    assert all(rid in archived for rid, archived in zip(engine.deleted, seen))


def test_a_merged_text_the_person_asked_to_forget_is_not_written(store):
    engine = _Engine(CARDS)
    report, _ = _tidy(store, engine, blocked={"Often worries about career"})
    assert "m4" in engine.cards and "m5" in engine.cards and engine.imported == []
    assert report["merged"] == 0 and report["skipped"] == 1


def test_a_small_memory_gets_dates_and_retirements_but_no_merges(store):
    engine = _Engine(CARDS)
    report, calls = _tidy(store, engine, merge=False)
    assert "m4" in engine.cards and engine.imported == [] and report["merged"] == 0
    assert '"merge"' not in _text(calls.writes[0]["messages"])


def test_a_card_still_there_after_delete_stops_the_run_loudly(store):
    engine = _Engine(CARDS)
    engine.keep_on_delete = {"m2"}
    with pytest.raises(RuntimeError):
        _tidy(store, engine)


def test_a_blocked_writer_changes_nothing(store):
    engine = _Engine(CARDS)
    with pytest.raises(Exception):
        _tidy(store, engine, calls=FakeProviderCalls(block="budget_exhausted"))
    assert len(engine.cards) == 10 and store.archived(O) == [] and store.expired_ids(O, _at(date(2030, 1, 1))) == set()


# --- review findings (24 Dec): each test fails if its fix is taken out --------------------------------------

def _forgetting_writer(engine, gone, plan=PLAN):
    """A writer that, while it 'thinks', sees the person forget some cards (the dashboard, a forget-me)."""
    def answer(messages, model, role):
        for rid in gone:
            engine.cards.pop(rid, None)
        return json.dumps(plan)
    return FakeProviderCalls(answer)


def test_a_forget_while_the_writer_runs_drops_the_actions_on_those_cards(store):
    engine = _Engine(CARDS)
    report, _ = _tidy(store, engine, calls=_forgetting_writer(engine, {"m4", "m2"}))
    assert engine.imported == []                              # no merged card made from a forgotten original
    assert "Worried about career" not in [r["text"] for r in store.archived(O)]
    assert "Lives in Chennai" not in [r["text"] for r in store.archived(O)]
    assert {"m5"} <= set(engine.cards) and report["merged"] == 0 and report["skipped"] >= 2


def test_a_forget_landing_during_the_import_removes_the_merged_card(store):
    engine, blocked = _Engine(CARDS), set()
    real_import = engine.import_records

    def import_then_forget(owner, records, **kw):
        out = real_import(owner, records, **kw)
        blocked.add("Asked about career again")              # the forget marker lands right after the import
        engine.cards.pop("m5", None)
        return out
    engine.import_records = import_then_forget
    calls = FakeProviderCalls(lambda m, model, role: json.dumps(PLAN))
    report = up.tidy_cards(engine, O, engine.list_records(O), calls=calls, model_id="x", upkeep=store,
                           is_blocked=lambda text, when: text in blocked, now=NOW, zone=UTC, run_id="r",
                           allow_merge=True)
    assert "new-tidy-r-1" not in engine.cards and report["merged"] == 0
    assert not any(r["merged_into"] for r in store.archived(O))


def test_forgetting_a_merged_card_takes_its_archived_originals_too(store):
    engine = _Engine(CARDS)
    _tidy(store, engine)
    assert [r["record_id"] for r in store.archived(O) if r["merged_into"] == "new-tidy-run1-1"] == ["m4", "m5"]
    assert store.forget_merged(O, {"new-tidy-run1-1"}) == 2
    assert not any(r["reason"] == "merged" for r in store.archived(O))


def test_a_merge_of_merges_is_forgotten_all_the_way_down(store):
    store.archive(O, [_card("a", "x"), _card("b", "y")], reason="merged", run_id="r1", now=1.0, merged_into="ab")
    store.archive(O, [_card("ab", "x and y"), _card("c", "z")], reason="merged", run_id="r2", now=2.0, merged_into="abc")
    assert store.forget_merged(O, {"abc"}) == 4 and store.archived(O) == []


def test_the_merged_card_takes_the_oldest_date_so_retention_still_reaches_it(store):
    engine = _Engine(CARDS)
    _tidy(store, engine)
    assert engine.imported[0]["created_at"] == CARDS[3].created_at   # card 4, the older of the two


def test_a_cut_off_answer_is_a_failure_not_a_tidy_up(store):
    class Cut(FakeProviderCalls):
        def write(self, *a, **k):
            reply = super().write(*a, **k)
            return type(reply)(reply.text, reply.model_id, 1, 1, truncated=True)
    engine = _Engine(CARDS)
    with pytest.raises(up.TidyFailed) as err:
        _tidy(store, engine, calls=Cut(lambda m, model, role: json.dumps(PLAN)))
    assert err.value.code == "writer_truncated" and len(engine.cards) == 10


def test_an_unreadable_answer_is_a_failure_not_a_tidy_up(store):
    with pytest.raises(up.TidyFailed) as err:
        _tidy(store, _Engine(CARDS), calls=FakeProviderCalls(lambda m, model, role: "sorry, I cannot"))
    assert err.value.code == "plan_unreadable"


def test_past_dates_count_towards_the_removal_cap():
    p = _plan({"expire": [{"card": i, "after": "2026-01-01"} for i in range(1, 6)]})
    assert p.expire == {}                                     # dating all 5 cards in the past removes none


def test_a_card_whose_date_passed_is_archived_on_the_next_run_without_the_model(store):
    engine = _Engine(CARDS)
    store.set_expiry(O, {"m6": "2026-12-01"}, UTC)
    report, calls = _tidy(store, engine, plan={})
    assert "m6" not in engine.cards and report["expired"] == 1
    assert "Trip to Kashi in May" not in _text(calls.writes[0]["messages"])   # not even shown to the writer


def test_card_dates_and_today_are_shown_in_the_persons_zone():
    # 10:00 IST on 24 Dec is 20:30 Pacific on 23 Dec: the card must read as said on the 24th
    card = _card("m1", "Exam tomorrow", "2026-12-23T20:30:00-08:00")
    text = _text(up.build_messages([card], date(2026, 12, 24), allow_merge=False, zone=IST))
    assert "1. [2026-12-24] Exam tomorrow" in text and "Today is 2026-12-24" in text


def test_failed_tries_are_capped_each_week(store):
    assert store.mark_failure(O, 1000.0) is False and store.failures(O) == 1
    assert store.mark_failure(O, 1000.0) is False and store.failures(O) == 2
    assert store.mark_failure(O, 1000.0) is True and store.failures(O) == 0
    assert store.last_run(O) == 1000.0                        # the week is used up: next turn in 7 days


def test_dates_of_today_and_later_count_towards_the_removal_cap_too():
    p = _plan({"expire": [{"card": i, "after": "2026-12-24"} for i in range(1, 6)]})
    assert p.expire == {}


def test_only_cards_learnt_within_a_week_of_each_other_are_merged(store):
    cards = [_card("a", "Worried about career", "2026-11-01T00:00:00+00:00"),
             _card("b", "Asked about career again", "2026-12-20T00:00:00+00:00")] + CARDS[6:]
    engine = _Engine(cards)
    report, _ = _tidy(store, engine, plan={"merge": [{"cards": [1, 2], "text": "Often worries about career"}]})
    assert engine.imported == [] and report["merged"] == 0 and {"a", "b"} <= set(engine.cards)


def test_no_paid_call_when_no_card_is_left_to_show(store):
    engine = _Engine([_card("m1", "Exam on 10 March")])
    store.set_expiry(O, {"m1": "2026-03-10"}, UTC)
    report, calls = _tidy(store, engine, plan={})
    assert calls.writes == [] and report["expired"] == 1


def test_a_failed_merge_import_is_counted_on_its_own(store):
    engine = _Engine(CARDS)
    engine.import_records = lambda owner, records, **kw: {"imported": [], "already_imported": [],
                                                           "failed": [{"source_record_id": "x", "code": "boom"}]}
    report, _ = _tidy(store, engine)
    assert report["merge_failed"] == 1 and {"m4", "m5"} <= set(engine.cards)
