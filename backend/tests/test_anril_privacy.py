"""Pilot privacy paths with no database, model or network."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from app.companion import memory, memory_forget, memory_search, store
from app.companion.memory_v3 import pilot

_real_erase_words = store.erase_words


@pytest.fixture
def privacy(monkeypatch):
    agent = {"id": "a", "privacy_mode": "A", "name": "agent"}
    person = {"id": "person"}
    monkeypatch.setattr(store, "find_end_user", AsyncMock(return_value=person))
    monkeypatch.setattr(store, "get_companion", AsyncMock(return_value=agent))
    legacy = []
    monkeypatch.setattr(
        memory, "_owner_visible", AsyncMock(return_value=(legacy, {"a": agent}))
    )
    records = [
        {
            "id": "p1",
            "fact": "My name is Jo",
            "source_message_ids": ["1"],
            "status": "confirmed",
        },
        {
            "id": "p2",
            "fact": "I run",
            "source_message_ids": ["2"],
            "status": "uncertain",
        },
    ]
    monkeypatch.setattr(pilot, "visible_records", AsyncMock(return_value=records))
    monkeypatch.setattr(pilot, "forget_records", AsyncMock())
    monkeypatch.setattr(store, "set_read_after", AsyncMock())
    monkeypatch.setattr(
        store,
        "erase_words",
        AsyncMock(return_value={"messages": 1, "pieces": 0, "capped": False}),
    )
    monkeypatch.setattr(store, "delete_fact", AsyncMock(return_value=True))
    monkeypatch.setattr(memory_forget, "hold", AsyncMock())
    monkeypatch.setattr(memory_search, "drop_facts", AsyncMock())
    monkeypatch.setattr(memory, "_forget_everywhere", Mock())
    return agent, legacy, records


def test_pilot_visible_only_for_owner_visible_character(privacy):
    agent, _, _ = privacy
    result = asyncio.run(memory.list_memory("tenant", "a", "external"))
    assert [f.id for f in result] == ["p2", "p1"]
    assert result[0].text.startswith("[uncertain]")
    pilot.visible_records.assert_awaited_once_with("tenant", "a", "person")
    agent["privacy_mode"] = "B"
    assert asyncio.run(memory.list_memory("tenant", "a", "external")) == []
    assert not asyncio.run(memory.forget_fact("tenant", "a", "external", "p1"))
    pilot.forget_records.assert_not_awaited()


def test_forget_pilot_cuts_off_and_redacts_evidence(privacy):
    _, _, records = privacy
    records[0].update(
        reason="I changed my name to Jo because I wanted it", reason_evidence_ids=["3"]
    )
    assert asyncio.run(memory.forget_fact("tenant", "a", "external", "p1"))
    pilot.forget_records.assert_awaited_once_with("tenant", "a", "person", ["p1"])
    store.delete_fact.assert_not_awaited()
    store.set_read_after.assert_awaited_once_with("tenant", "person")
    assert [
        (call.args[-1], call.kwargs) for call in store.erase_words.await_args_list
    ] == [
        (records[0]["fact"], {"companion_id": "a", "message_ids": ["1", "3"]}),
        (records[0]["reason"], {"companion_id": "a", "message_ids": ["3"]}),
    ]
    memory_forget.hold.assert_awaited()
    memory._forget_everywhere.assert_called()


@pytest.mark.parametrize(
    "quote,source,ids",
    [
        ("name is Jo", None, ["p1"]),
        ("name is Jo", "3", []),
        ("", "2", ["p2"]),
        ("other thing", None, []),
    ],
)
def test_legacy_delete_fences_pending_and_matches_only_exact_evidence(
    privacy, quote, source, ids
):
    _, legacy, _ = privacy
    legacy.append(
        {
            "id": "legacy",
            "text": "A fact",
            "quote": quote,
            "companion_id": "a",
            "source_message_id": source,
        }
    )
    assert asyncio.run(memory.forget_fact("tenant", "a", "external", "legacy"))
    pilot.forget_records.assert_awaited_once_with("tenant", "a", "person", ids)
    store.delete_fact.assert_awaited_once()


@pytest.mark.parametrize(
    "function,hook",
    [(store.forget_end_user, "forget_user"), (store.delete_companion, "forget_agent")],
)
def test_erase_failure_is_visible_before_remote_delete(monkeypatch, function, hook):
    monkeypatch.setattr(pilot, hook, AsyncMock(side_effect=OSError("disk")))
    db = Mock()
    monkeypatch.setattr(store, "get_supabase", db)
    with pytest.raises(OSError):
        asyncio.run(function("tenant", "id"))
    getattr(pilot, hook).assert_awaited_once_with("tenant", "id")
    db.assert_not_called()


def test_pilot_deletion_same_words_elsewhere_are_untouched(privacy):
    records = privacy[2]
    records[1]["fact"] = records[0]["fact"]
    assert asyncio.run(memory.forget_fact("tenant", "a", "external", "p1"))
    pilot.forget_records.assert_awaited_once_with("tenant", "a", "person", ["p1"])


def test_pilot_redaction_is_limited_to_quoted_message_and_character(monkeypatch):
    from tests.fake_supabase import FakeSupabase

    db = FakeSupabase()
    monkeypatch.setattr(store, "get_supabase", lambda: db)
    for agent, mid in [("a", "1"), ("a", "2"), ("b", "3")]:
        scope = {"tenant_id": "tenant", "companion_id": agent, "end_user_id": "person"}
        db.add(
            "companion_messages",
            **scope,
            role="user",
            id=mid,
            content="I run",
            created_at=mid,
        )
        db.add(
            "companion_memory_chunks",
            **scope,
            kind="messages",
            id=mid,
            source_key=mid,
            text="I run",
            created_at=mid,
        )
    asyncio.run(
        store.erase_words(
            "tenant", "person", "I run", companion_id="a", message_ids=["1", "3"]
        )
    )
    for table in ["companion_messages", "companion_memory_chunks"]:
        assert [m["id"] for m in db.rows(table)] == ["2", "3"]


def test_delayed_reason_redacts_repeated_action_and_correction_chain(
    monkeypatch, privacy
):
    from tests.fake_supabase import FakeSupabase

    db = FakeSupabase()
    monkeypatch.setattr(store, "get_supabase", lambda: db)
    monkeypatch.setattr(store, "erase_words", _real_erase_words)
    records = privacy[2]
    records[0].update(reason="I like Jo", reason_evidence_ids=["3"])
    records.extend(
        [
            {
                "id": "p3",
                "fact": "Correction, my name is J",
                "status": "superseded",
                "source_message_ids": ["4"],
                "supersedes": ["p1"],
            },
            {
                "id": "p4",
                "fact": "My name is Joe",
                "status": "conflicting",
                "source_message_ids": ["5"],
                "conflicts_with": ["p3"],
            },
        ]
    )
    for mid, text in enumerate(
        [
            "My name is Jo",
            "I run",
            "My name is Jo because I like Jo",
            "Correction, my name is J",
            "My name is Joe",
            "My name is Jo",
        ],
        1,
    ):
        db.add(
            "companion_messages",
            tenant_id="tenant",
            companion_id="a",
            end_user_id="person",
            role="user",
            id=str(mid),
            content=text,
            created_at=str(mid),
        )
    assert asyncio.run(memory.forget_fact("tenant", "a", "external", "p1"))
    assert set(pilot.forget_records.await_args.args[-1]) == {"p1", "p3", "p4"}
    assert {m["id"]: m["content"] for m in db.rows("companion_messages")} == {
        "2": "I run",
        "3": "because",
        "6": "My name is Jo",
    }
