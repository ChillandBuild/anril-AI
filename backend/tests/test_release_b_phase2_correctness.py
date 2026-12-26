"""Phase 2A regression tests: memory correctness, safe partial updates, invented dates,
consolidated memory corrections, relative attribution, deleted-memory non-reappearance,
and all 8 SINGLE_SLOTS replacements."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from app.companion.memory_v3 import memory_rules as mr
from app.companion.release_b_engines import upkeep as up
from app.companion.release_b_engines.contract import Owner, RecordView, WriterReply

pytest.importorskip("mem0")

T, A, U = "tenant-a", "agent-1", "user-1"
OWNER = Owner(T, A, U, "conv-1")
BASE_TIME = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)


def test_rules_prompt_stays_within_json_budget():
    assert len(mr.RULES) == 1856
    assert len(json.dumps(mr.RULES)) <= 1900


def test_partial_outdated_unsafe_leftover_flags_old_memory_instead_of_misattributing():
    old = "User is worried that their son may have lost his job and is alone in Delhi."
    shown = {"1": old}
    items = [
        {
            "text": "User's son got a new job.",
            "attributed_to": "user",
            "replaces": ["1"],
            "still_true": "and is alone in Delhi.",
        }
    ]
    labels, extra = mr.read_labels(items, shown, "Good news, my son got a new job!")
    # Never misattribute "is alone in Delhi." to the user and never blindly delete the old memory.
    assert extra == []
    new_meta = labels["User's son got a new job."]
    assert mr.REPLACES_KEY not in new_meta
    assert mr.PARTIALLY_OUTDATED_KEY in new_meta
    assert mr.text_key(old) in new_meta[mr.PARTIALLY_OUTDATED_KEY]


def test_partial_outdated_missing_still_true_does_not_flag():
    old = "User lives in Madurai and works at a bank."
    items = [{"text": "User moved to Salem.", "attributed_to": "user", "replaces": ["1"]}]
    labels, extra = mr.read_labels(items, {"1": old}, "I moved to Salem")
    assert extra == []
    assert labels == {}


def test_partial_outdated_relative_attribution_guards_hold():
    assert mr._left_over(["User lives in Canada"], "User's brother is a doctor and lives in Canada") is None
    assert mr._left_over(["User is from Erode"], "User's wife is from Erode") is None
    assert mr._left_over(["User is alone in Delhi"], "User's son lost his job and is alone in Delhi") is None


def test_city_change_retains_unrelated_hometown_and_archives_old_city():
    old = "User is currently in Madurai and is originally from Thanjavur."
    items = [
        {
            "text": "Lives in Salem.",
            "attributed_to": "user",
            "slot": "home_city",
            "replaces": ["1"],
            "still_true": "User is originally from Thanjavur",
        }
    ]
    labels, extra = mr.read_labels(items, {"1": old}, "I moved to Salem.")
    assert extra == [{"text": "User is originally from Thanjavur", "attributed_to": "user"}]
    assert labels["Lives in Salem."][mr.SLOT_KEY] == "home_city"
    assert mr.text_key(old) in labels["Lives in Salem."][mr.LOSES_TO_KEY]
    assert mr.text_key(old) in labels["User is originally from Thanjavur"][mr.REPLACES_KEY]


def test_invented_dates_flagged_only_when_ungrounded():
    # Known Failure 2: friend closes shop with no date mentioned.
    assert mr.invented_dates("Friend closed his shop on December 16, 2026.", "My friend closed his shop.") == [
        "December 16, 2026"
    ]
    assert mr.invented_dates("Started a new business on 2026-12-16.", "I started a new business.") == [
        "2026-12-16"
    ]
    assert mr.invented_dates("Wedding fixed for 14/05/2027.", "My sister's wedding is fixed.") == [
        "14/05/2027"
    ]
    # Grounded exact date (same calendar date, different format) is NOT flagged.
    assert mr.invented_dates("Exam on December 16, 2026.", "My exam is on 16/12/2026.") == []
    assert mr.invented_dates("Trip on 2026-12-16.", "Going on a trip on 16 Dec 2026.") == []
    assert mr.invented_dates("Event on May 14.", "Event is on May 14.") == []
    # Grounded relative-date cues in English, Tanglish, or Tamil are NOT flagged.
    assert mr.invented_dates("Moved to Salem on December 16, 2026.", "I moved to Salem yesterday.") == []
    assert mr.invented_dates("Shop closed on December 16, 2026.", "Friend shop nethu close aayiduchu.") == []
    assert mr.invented_dates("Met doctor on December 16, 2026.", "இன்று டாக்டரை பார்த்தேன்.") == []

    labels, _ = mr.read_labels(
        [{"text": "Friend closed his shop on December 16, 2026.", "attributed_to": "user"}],
        {},
        "My friend closed his shop.",
    )
    assert labels["Friend closed his shop on December 16, 2026."][mr.INVENTED_DATES_KEY] == ["December 16, 2026"]


class _FakeEngine:
    def __init__(self, records: list[RecordView]):
        self._records = {r.record_id: r for r in records}
        self.imported: list[dict] = []
        self.deleted: list[str] = []

    def list_records(self, owner: Owner) -> list[RecordView]:
        return list(self._records.values())

    def forget_one(self, owner: Owner, record_id: str) -> bool:
        existed = record_id in self._records
        self._records.pop(record_id, None)
        if existed:
            self.deleted.append(record_id)
        return existed

    def verify_absent(self, owner: Owner, record_ids: list[str]) -> bool:
        return all(rid not in self._records for rid in record_ids)

    def import_records(self, owner: Owner, records: list[dict], *, migration_id: str, calls) -> dict:
        imported = []
        for idx, rec in enumerate(records, 1):
            new_id = f"merged-{len(self._records) + idx}"
            meta = rec.get("metadata") or {}
            self._records[new_id] = RecordView(
                record_id=new_id,
                text=rec["text"],
                created_at=rec.get("created_at"),
                slot=meta.get(mr.SLOT_KEY),
            )
            self.imported.append(rec)
            imported.append({"source_record_id": rec["source_record_id"], "id": new_id, "status": "imported"})
        return {"imported": imported, "already_imported": [], "failed": []}


class _FakeCalls:
    def __init__(self, text: str):
        self._text = text

    def write(self, messages, **kwargs):
        return WriterReply(self._text, "test-writer", 10, 10)


@pytest.mark.parametrize("slot", mr.SINGLE_SLOTS)
def test_all_eight_single_slots_replace_older_and_archive_superseded(tmp_path, slot):
    old_card = RecordView(
        record_id=f"old-{slot}",
        text=f"Old {slot} value",
        created_at=BASE_TIME.isoformat(),
        said_at=BASE_TIME.isoformat(),
        slot=slot,
    )
    new_card = RecordView(
        record_id=f"new-{slot}",
        text=f"New {slot} value",
        created_at=(BASE_TIME + timedelta(hours=1)).isoformat(),
        said_at=(BASE_TIME + timedelta(hours=1)).isoformat(),
        slot=slot,
    )
    other_card = RecordView(
        record_id="keep-child",
        text="Has a son named Kavin",
        created_at=BASE_TIME.isoformat(),
        said_at=BASE_TIME.isoformat(),
        slot=None,
    )
    engine = _FakeEngine([old_card, new_card, other_card])
    upkeep = up.UpkeepStore(tmp_path / "upkeep.sqlite3")
    try:
        removed = up.retire_replaced(
            engine, OWNER, upkeep, run_id=f"r-{slot}", now=BASE_TIME.timestamp() + 3600,
            is_blocked=lambda _t, _at: False,
        )
        assert removed == 1
        live_ids = {r.record_id for r in engine.list_records(OWNER)}
        assert live_ids == {f"new-{slot}", "keep-child"}
        archived = upkeep.archived(OWNER)
        assert [(a["record_id"], a["reason"]) for a in archived] == [(f"old-{slot}", "superseded")]
    finally:
        upkeep.close()


def test_preferred_name_change_leaves_only_latest_name(tmp_path):
    old = RecordView("r1", "Preferred name is Arjun", created_at=BASE_TIME.isoformat(), slot="name", said_at=BASE_TIME.isoformat())
    new = RecordView(
        "r2",
        "Preferred name is Karthik",
        created_at=(BASE_TIME + timedelta(days=1)).isoformat(),
        slot="name",
        said_at=(BASE_TIME + timedelta(days=1)).isoformat(),
    )
    engine = _FakeEngine([old, new])
    upkeep = up.UpkeepStore(tmp_path / "upkeep.sqlite3")
    try:
        assert up.retire_replaced(
            engine, OWNER, upkeep, run_id="name-change", now=(BASE_TIME + timedelta(days=1)).timestamp(),
            is_blocked=lambda _t, _at: False,
        ) == 1
        assert [r.text for r in engine.list_records(OWNER)] == ["Preferred name is Karthik"]
        assert [a["text"] for a in upkeep.archived(OWNER)] == ["Preferred name is Arjun"]
    finally:
        upkeep.close()


def test_children_slot_never_auto_replaces(tmp_path):
    assert "children" not in mr.SINGLE_SLOTS
    labels, _ = mr.read_labels(
        [{"text": "Has a daughter", "attributed_to": "user", "slot": "children"}],
        {"1": "Has a son"},
        "I also have a daughter",
    )
    assert labels == {}


def test_tidy_merge_preserves_shared_slot_and_allows_subsequent_replacement(tmp_path):
    c1 = RecordView("c1", "Lives in Chennai", created_at=BASE_TIME.isoformat(), slot="home_city", said_at=BASE_TIME.isoformat())
    c2 = RecordView(
        "c2", "Currently living in Chennai", created_at=(BASE_TIME + timedelta(days=1)).isoformat(),
        slot="home_city", said_at=(BASE_TIME + timedelta(days=1)).isoformat(),
    )
    c3 = RecordView("c3", "Likes tea", created_at=(BASE_TIME + timedelta(days=2)).isoformat(), slot=None)
    c4 = RecordView("c4", "Works in finance", created_at=(BASE_TIME + timedelta(days=2)).isoformat(), slot="job")
    c5 = RecordView("c5", "Has a dog", created_at=(BASE_TIME + timedelta(days=2)).isoformat(), slot=None)
    engine = _FakeEngine([c1, c2, c3, c4, c5])
    upkeep = up.UpkeepStore(tmp_path / "upkeep.sqlite3")
    try:
        plan = json.dumps({"expire": [], "superseded": [], "merge": [{"cards": [1, 2], "text": "Lives in Chennai"}]})
        rep = up.tidy_cards(
            engine, OWNER, engine.list_records(OWNER),
            calls=_FakeCalls(plan), model_id="m", upkeep=upkeep,
            is_blocked=lambda _t, _at: False,
            now=BASE_TIME + timedelta(days=2), zone=up.ZoneInfo("UTC"),
            run_id="t1", allow_merge=True,
        )
        assert rep["merged"] == 1
        assert engine.imported[0]["metadata"] == {mr.SLOT_KEY: "home_city"}

        # A newer home_city fact cleanly replaces the merged consolidated card!
        later = BASE_TIME + timedelta(days=5)
        merged_id = next(r.record_id for r in engine.list_records(OWNER) if r.record_id.startswith("merged-"))
        engine._records["new-city"] = RecordView(
            "new-city", "Lives in Coimbatore", later.isoformat(), slot="home_city", said_at=later.isoformat()
        )
        removed = up.retire_replaced(
            engine, OWNER, upkeep, run_id="t2", now=later.timestamp(),
            is_blocked=lambda _t, _at: False,
        )
        assert removed == 1
        assert merged_id not in {r.record_id for r in engine.list_records(OWNER)}
        assert "new-city" in {r.record_id for r in engine.list_records(OWNER)}
    finally:
        upkeep.close()


def test_tidy_merge_does_not_stamp_slot_when_slots_differ(tmp_path):
    c1 = RecordView("c1", "Lives in Chennai", created_at=BASE_TIME.isoformat(), slot="home_city")
    c2 = RecordView("c2", "Works at a bank in Chennai", created_at=BASE_TIME.isoformat(), slot="job")
    c3 = RecordView("c3", "Has a dog", created_at=BASE_TIME.isoformat())
    c4 = RecordView("c4", "Likes coffee", created_at=BASE_TIME.isoformat())
    c5 = RecordView("c5", "Reads novels", created_at=BASE_TIME.isoformat())
    engine = _FakeEngine([c1, c2, c3, c4, c5])
    upkeep = up.UpkeepStore(tmp_path / "upkeep.sqlite3")
    try:
        plan = json.dumps({"expire": [], "superseded": [], "merge": [{"cards": [1, 2], "text": "Lives and works at a bank in Chennai"}]})
        up.tidy_cards(
            engine, OWNER, engine.list_records(OWNER),
            calls=_FakeCalls(plan), model_id="m", upkeep=upkeep,
            is_blocked=lambda _t, _at: False,
            now=BASE_TIME + timedelta(days=1), zone=up.ZoneInfo("UTC"),
            run_id="t-mixed", allow_merge=True,
        )
        assert "metadata" not in engine.imported[0]
    finally:
        upkeep.close()


def test_deleted_or_blocked_memories_never_reappear_via_tidy_merge(tmp_path):
    c1 = RecordView("c1", "Allergic to peanuts", created_at=BASE_TIME.isoformat())
    c2 = RecordView("c2", "Has peanut allergy", created_at=BASE_TIME.isoformat())
    c3 = RecordView("c3", "Lives in Trichy", created_at=BASE_TIME.isoformat())
    c4 = RecordView("c4", "Likes filter coffee", created_at=BASE_TIME.isoformat())
    c5 = RecordView("c5", "Has a cat", created_at=BASE_TIME.isoformat())
    engine = _FakeEngine([c1, c2, c3, c4, c5])
    upkeep = up.UpkeepStore(tmp_path / "upkeep.sqlite3")
    blocked_text = {"Allergic to peanuts", "Has peanut allergy"}
    try:
        plan = json.dumps({"expire": [], "superseded": [], "merge": [{"cards": [1, 2], "text": "Allergic to peanuts"}]})
        rep = up.tidy_cards(
            engine, OWNER, engine.list_records(OWNER),
            calls=_FakeCalls(plan), model_id="m", upkeep=upkeep,
            is_blocked=lambda t, _at: t in blocked_text,
            now=BASE_TIME + timedelta(days=1), zone=up.ZoneInfo("UTC"),
            run_id="t-blocked", allow_merge=True,
        )
        assert rep["merged"] == 0
        assert rep["skipped"] >= 1
        assert engine.imported == []
    finally:
        upkeep.close()


def test_custom_extraction_instructions_reach_mem0_prompt_and_default_is_unchanged():
    from app.companion.memory_v3 import mem0_native

    seen: list[str] = []

    class _DummyMM:
        @staticmethod
        def generate_additive_extraction_prompt(*args, **kwargs):
            seen.append(kwargs.get("custom_instructions") or "")
            return kwargs.get("custom_instructions") or ""

    mem0_native._date_messages(_DummyMM)
    with mem0_native.anril_rules("Lives in Salem."):
        _DummyMM.generate_additive_extraction_prompt(existing_memories=[])
    with mem0_native.anril_rules("Lives in Salem.", custom_instructions="Focus on allergies and city."):
        _DummyMM.generate_additive_extraction_prompt(existing_memories=[])

    assert seen[0] == mr.RULES
    assert mr.RULES in seen[1]
    assert "Focus on allergies and city." in seen[1]


def test_mem0_engine_retrieve_annotates_partially_outdated_memory(tmp_path):
    from types import SimpleNamespace
    from app.companion.release_b_engines import mem0_engine as me

    old_text = "User is worried that their son may have lost his job and is alone in Delhi."
    new_text = "User's son got a new job."
    old_key = mr.text_key(old_text)

    class _FakeInnerEngine:
        def get_all(self, _scope):
            return [
                {"id": "1", "memory": old_text, "metadata": {}},
                {"id": "2", "memory": new_text, "metadata": {mr.PARTIALLY_OUTDATED_KEY: [old_key]}},
            ]

    class _FakeAdapter:
        def build_reply_context(self, _scope, views):
            class _Block:
                context_text = "\n".join(f"- {v.text}" for v in views)
            return _Block()

    class _FakeRuntime:
        engine = _FakeInnerEngine()
        adapter = _FakeAdapter()

        def search(self, _identity, _query, top_k=8, threshold=0.0):
            return [
                SimpleNamespace(
                    native_id="1", text=old_text, score=0.9, observed_at=BASE_TIME.isoformat(),
                    native_metadata={},
                )
            ]

    eng = object.__new__(me.Mem0ReleaseBEngine)
    eng._runtime = _FakeRuntime()
    eng._identity = lambda owner: type(
        "_Id", (), {
            "idempotency_key": lambda _self, k: f"{owner.user_id}:{k}",
            "to_scope": lambda _self: None,
        }
    )()
    got = eng.retrieve(OWNER, "son job", calls=object(), now=BASE_TIME)
    assert "[partially outdated — verify before stating as current]" in got.context_text
    records = {r.record_id: r for r in eng.list_records(OWNER)}
    assert records["1"].partially_outdated is True
    assert records["2"].partially_outdated is False

