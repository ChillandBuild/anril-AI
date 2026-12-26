import json
from datetime import timedelta

import pytest

from app.companion.jothidar_replay import JothidarReplay
from app.companion.jothidar_replay_inventory import CUTOFF
from app.companion.jothidar_replay_source import SourceSnapshotError, inventory_from_snapshot, main
from tests.test_jothidar_replay import FLASH_LITE, OWNER, REVISION, SCOPE, journal, revision, transport

PRIVATE_TEXT = "எனக்கு மல்லிகை தேநீர் பிடிக்கும்"
ASSISTANT_TEXT = "The assistant has a dog."


def dump_rows(pairs=1):
    owner_fields = {"tenant_id": SCOPE.tenant_id, "companion_id": SCOPE.agent_id, "end_user_id": OWNER.user_id}
    conversation = {"id": OWNER.conversation_id, **owner_fields, "message_count": pairs * 2}
    owner_fields["conversation_id"] = OWNER.conversation_id
    messages = []
    controls = []
    for i in range(pairs):
        for j, role in enumerate(("user", "assistant")):
            messages.append({
                "id": f"{role}-{i}", **owner_fields, "role": role,
                "created_at": (CUTOFF + timedelta(seconds=2 * i + j)).isoformat(),
                "content": PRIVATE_TEXT if role == "user" else ASSISTANT_TEXT,
            })
        controls.append({
            "message_id": f"user-{i}", **owner_fields, "timezone": "Asia/Kolkata",
            "memory_allowed_when_said": True, "erased": False,
        })

    return {
        "complete": True, "through": (CUTOFF + timedelta(days=1)).isoformat(), "control_revision": REVISION,
        "companion_end_users": [{
            "id": OWNER.user_id, "tenant_id": SCOPE.tenant_id, "external_user_id": "customer-source-only",
            "timezone": "America/Chicago", "forgotten_at": None, "chat_read_after": None,
        }],
        "companion_conversations": [conversation], "companion_messages": list(reversed(messages)),
        "message_controls": controls,
    }


def test_saved_rows_go_through_native_replay_with_correct_utterance_timezone(journal):
    events = []
    inventory = inventory_from_snapshot(dump_rows(), SCOPE)
    assert inventory.items[0].exchange.timezone_name == "Asia/Kolkata"
    assert inventory.items[0].exchange.said_on == "2026-12-08"
    replay = JothidarReplay(journal, transport(events), writer_model_id=FLASH_LITE)
    try:
        report = replay.run(inventory, active_revision=revision)
        assert report["processed_exchanges"] == 1
        writer_call = next(payload for role, _, payload in events if role == "writer")
        prompt = json.dumps(writer_call, ensure_ascii=False)
        assert PRIVATE_TEXT in prompt
        assert ASSISTANT_TEXT not in prompt
        assert "2026-12-08" in prompt
    finally:
        replay.close()


@pytest.mark.parametrize(
    "case, expected",
    [
        ("time_tie", "ambiguous_message_order"),
        ("two_user_turns", "ambiguous_exchange_pair"),
        ("wrong_explicit_reply", "ambiguous_exchange_pair"),
        ("wrong_message_owner", "message_owner_mismatch"),
        ("wrong_control_owner", "message_control_owner_mismatch"),
        ("gap", "conversation_message_count_mismatch"),
        ("missing_control", "incomplete_message_controls"),
        ("missing_historical_timezone", "missing_historical_timezone"),
    ],
)
def test_invalid_snapshot_fails_closed(case, expected):
    rows = dump_rows()
    latest, first = rows["companion_messages"]
    control = rows["message_controls"][0]
    if case == "time_tie":
        latest["created_at"] = first["created_at"]
    elif case == "two_user_turns":
        latest["role"] = "user"
    elif case == "wrong_explicit_reply":
        control["assistant_message_id"] = "another-answer"
    elif case == "wrong_message_owner":
        latest["end_user_id"] = "another-person"
    elif case == "wrong_control_owner":
        control["end_user_id"] = "another-person"
    elif case == "gap":
        rows["companion_conversations"][0]["message_count"] += 2
    elif case == "missing_control":
        rows["message_controls"].clear()
    elif case == "missing_historical_timezone":
        control.pop("timezone")
    with pytest.raises(SourceSnapshotError, match=expected):
        inventory_from_snapshot(rows, SCOPE)


def test_snapshot_applies_disabled_erased_and_delete_boundary_controls():
    rows = dump_rows(pairs=4)
    person = rows["companion_end_users"][0]
    person["chat_read_after"] = CUTOFF.isoformat()
    rows["message_controls"][1]["memory_allowed_when_said"] = False
    rows["message_controls"][2]["erased"] = True
    result = inventory_from_snapshot(rows, SCOPE)
    assert result.reason_counts == {
        "deletion_boundary": 1, "memory_off_when_said": 1, "forgotten_or_erased": 1, "eligible": 1,
    }
    assert [item.user_message_id for item in result.items] == ["user-3"]


def test_dry_run_prints_aggregates_and_redacts_errors(tmp_path, capsys):
    path = tmp_path / "snapshot.json"
    options = ["--snapshot", str(path), "--tenant-id", SCOPE.tenant_id, "--agent-id", SCOPE.agent_id]
    rows = dump_rows()
    path.write_text(json.dumps(rows), encoding="utf-8")
    assert main(options) == 0
    output = capsys.readouterr().out
    assert json.loads(output)["eligible_exchanges"] == 1
    assert json.loads(output)["dry_run"]
    assert all(value not in output for value in (PRIVATE_TEXT, ASSISTANT_TEXT, "customer-source-only", OWNER.user_id))

    rows["message_controls"][0]["timezone"] = "customer-source-only"
    path.write_text(json.dumps(rows), encoding="utf-8")
    assert main(options) == 2
    output = capsys.readouterr()
    assert json.loads(output.out)["error"] == "missing_historical_timezone"
    assert "customer-source-only" not in output.out
    assert not output.err


def _with_unanswered(position, at):
    """dump_rows() plus one customer message that never got a reply."""
    rows = dump_rows(pairs=2)
    if at < CUTOFF:        # put the first whole exchange before the cutoff as well
        for message in rows["companion_messages"]:
            if message["id"].endswith("-0"):
                offset = 0 if message["role"] == "user" else 1
                message["created_at"] = (CUTOFF - timedelta(days=15) + timedelta(seconds=offset)).isoformat()
    template = next(row for row in rows["companion_messages"] if row["id"] == "user-0")
    rows["companion_messages"].append({**template, "id": f"unanswered-{position}", "created_at": at.isoformat()})
    rows["message_controls"].append({**rows["message_controls"][0], "message_id": f"unanswered-{position}"})
    rows["companion_conversations"][0]["message_count"] += 1
    return rows


@pytest.mark.parametrize("position, days", [("first", 20), ("middle", 10)])
def test_an_unanswered_message_from_before_the_cutoff_does_not_reject_the_snapshot(position, days):
    result = inventory_from_snapshot(_with_unanswered(position, CUTOFF - timedelta(days=days)), SCOPE)
    assert [item.user_message_id for item in result.items] == ["user-1"]
    assert result.reason_counts == {"before_cutoff": 1, "eligible": 1}


def test_an_unanswered_message_from_the_cutoff_onward_still_fails_closed():
    with pytest.raises(SourceSnapshotError, match="ambiguous_exchange_pair"):
        inventory_from_snapshot(_with_unanswered("late", CUTOFF + timedelta(hours=1)), SCOPE)


def test_an_unanswered_early_message_still_needs_its_control_row():
    rows = _with_unanswered("middle", CUTOFF - timedelta(days=10))
    rows["message_controls"].pop()
    with pytest.raises(SourceSnapshotError, match="incomplete_message_controls"):
        inventory_from_snapshot(rows, SCOPE)
