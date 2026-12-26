"""Dry-run a local JSON snapshot of Anril conversations without connecting to a database."""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime
import json
from pathlib import Path
from typing import Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.companion.jothidar_replay_inventory import CUTOFF, Inventory, ReplayScope, SavedExchange, SourcePerson, build_inventory
from app.companion.release_b_engines.contract import Owner


class SourceSnapshotError(ValueError):
    """A fixed, privacy-safe validation code."""


def _table(snapshot: Mapping, name: str, key: str) -> dict[str, dict]:
    rows = snapshot.get(name)
    if not isinstance(rows, list):
        raise SourceSnapshotError("missing_snapshot_table")
    indexed = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get(key), str) or not row[key].strip():
            raise SourceSnapshotError("invalid_snapshot_row")
        if row[key] in indexed:
            raise SourceSnapshotError("duplicate_snapshot_row")
        indexed[row[key]] = row
    return indexed


def _timestamp(value: object) -> datetime:
    if not isinstance(value, str):
        raise SourceSnapshotError("invalid_source_timestamp")
    try:
        at = datetime.fromisoformat(value)
        if at.utcoffset() is not None:
            return at
    except ValueError:
        pass
    raise SourceSnapshotError("invalid_source_timestamp")


def _people(rows: dict, scope: ReplayScope) -> list[SourcePerson]:
    people = []
    for identifier, row in rows.items():
        if row.get("tenant_id") != scope.tenant_id:
            raise SourceSnapshotError("source_scope_mismatch")
        external_key = row.get("external_user_id")
        if not isinstance(external_key, str) or "forgotten_at" not in row or "chat_read_after" not in row:
            raise SourceSnapshotError("incomplete_person_controls")
        forgotten = row["forgotten_at"]
        edge = row["chat_read_after"]
        if forgotten is not None:
            _timestamp(forgotten)
        people.append(SourcePerson(scope.tenant_id, identifier, external_key, forgotten is not None,
                                   _timestamp(edge) if edge is not None else None))
    return people


def _group_messages(conversations: dict, messages: dict, scope: ReplayScope,
                    people: dict, through: datetime) -> dict:
    grouped = defaultdict(list)
    for row in conversations.values():
        if ((row.get("tenant_id"), row.get("companion_id")) != (scope.tenant_id, scope.agent_id)
                or row.get("end_user_id") not in people):
            raise SourceSnapshotError("source_scope_mismatch")

    for identifier, message in messages.items():
        conversation = conversations.get(message.get("conversation_id"))
        if (conversation is None or message.get("end_user_id") != conversation["end_user_id"]
                or (message.get("tenant_id"), message.get("companion_id")) != (scope.tenant_id, scope.agent_id)):
            raise SourceSnapshotError("message_owner_mismatch")
        observed = _timestamp(message.get("created_at"))
        if observed > through:
            raise SourceSnapshotError("message_after_watermark")
        grouped[conversation["id"]].append((observed, identifier, message))
    return grouped


def _pair(owner: Owner, rows: list, controls: dict) -> list[SavedExchange]:
    rows.sort(key=lambda entry: entry[0])
    times = [entry[0] for entry in rows]
    if len(set(times)) != len(times):
        raise SourceSnapshotError("ambiguous_message_order")
    # A message from before the cutoff that never got its reply is not replayed, so it must not reject the
    # whole snapshot (two exist, 20 and 23 November). From the cutoff onward an unpaired message still does.
    paired = []
    for index, row in enumerate(rows):
        following = rows[index + 1][2].get("role") if index + 1 < len(rows) else None
        if row[2].get("role") == "user" and row[0] < CUTOFF and following in (None, "user"):
            if controls.pop(row[1], None) is None:
                raise SourceSnapshotError("incomplete_message_controls")
            continue
        paired.append(row)
    rows = paired
    if len(rows) % 2:
        raise SourceSnapshotError("ambiguous_exchange_pair")
    result = []
    for user, answer in zip(rows[::2], rows[1::2]):
        user_at, user_id, user_row = user
        answer_at, answer_id, answer_row = answer
        if user_row.get("role") != "user" or answer_row.get("role") != "assistant":
            raise SourceSnapshotError("ambiguous_exchange_pair")
        control = controls.pop(user_id, None)
        if (control is None or type(control.get("memory_allowed_when_said")) is not bool
                or type(control.get("erased")) is not bool):
            raise SourceSnapshotError("incomplete_message_controls")
        if (control.get("tenant_id"), control.get("companion_id"), control.get("end_user_id")) != (
            owner.tenant_id, owner.agent_id, owner.user_id,
        ):
            raise SourceSnapshotError("message_control_owner_mismatch")
        if "assistant_message_id" in control and control["assistant_message_id"] != answer_id:
            raise SourceSnapshotError("ambiguous_exchange_pair")
        zone = control.get("timezone")
        try:
            if not isinstance(zone, str):
                raise ValueError
            ZoneInfo(zone)
        except (ValueError, ZoneInfoNotFoundError):
            raise SourceSnapshotError("missing_historical_timezone") from None
        if not isinstance(user_row.get("content"), str):
            raise SourceSnapshotError("missing_user_message_content")
        result.append(SavedExchange(owner, user_id, answer_id, user_at, answer_at, zone, user_row["content"],
                                    control["memory_allowed_when_said"], erased=control["erased"]))
    return result


def inventory_from_snapshot(snapshot: Mapping, scope: ReplayScope) -> Inventory:
    """Read the three companion tables and a reviewed message_controls sidecar.

    The sidecar supplies each user row's original time zone and memory eligibility.
    The snapshot producer must verify completeness, the watermark and the control revision.
    """

    if not isinstance(snapshot, dict) or snapshot.get("complete") is not True:
        raise SourceSnapshotError("snapshot_completeness_unverified")
    through = _timestamp(snapshot.get("through"))
    revision = snapshot.get("control_revision")
    if not isinstance(revision, str) or not revision.strip():
        raise SourceSnapshotError("missing_control_revision")

    people = _table(snapshot, "companion_end_users", "id")
    conversations = _table(snapshot, "companion_conversations", "id")
    messages = _table(snapshot, "companion_messages", "id")
    controls = _table(snapshot, "message_controls", "message_id")
    source_people = _people(people, scope)
    grouped = _group_messages(conversations, messages, scope, people, through)

    pairs = []
    for identifier, row in conversations.items():
        members = grouped[identifier]
        if type(row.get("message_count")) is not int or row["message_count"] != len(members):
            raise SourceSnapshotError("conversation_message_count_mismatch")
        pairs.extend(_pair(Owner(scope.tenant_id, scope.agent_id, row["end_user_id"], identifier), members, controls))

    if controls:
        raise SourceSnapshotError("unmatched_message_controls")
    try:
        return build_inventory(scope, source_people, pairs, through=through, control_revision=revision)
    except ValueError:
        raise SourceSnapshotError("invalid_replay_inventory") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", required=True, type=Path)
    parser.add_argument("--tenant-id", required=True)
    parser.add_argument("--agent-id", required=True)
    args = parser.parse_args(argv)
    try:
        scope = ReplayScope(args.tenant_id, args.agent_id)
        with args.snapshot.open(encoding="utf-8") as source:
            snapshot = json.load(source)
        result = inventory_from_snapshot(snapshot, scope)
    except SourceSnapshotError as exc:
        print(json.dumps({"error": str(exc), "dry_run": True}))
        return 2
    except (OSError, ValueError, TypeError):
        print(json.dumps({"error": "snapshot_unreadable_or_invalid", "dry_run": True}))
        return 2
    print(json.dumps({"dry_run": True, **result.report()}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
