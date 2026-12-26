"""Read one character's saved chats for the replay, through a connection that can only read.

Every query runs in a READ ONLY, REPEATABLE READ transaction, so Postgres itself refuses a write and all four tables
are seen at one moment. Message text leaves the database only for customers' own messages from the cutoff onward:
older messages and the character's replies come back empty, because the replay never uses them.

`through` is the moment the snapshot stops. Repeating a read with the same moment gives the same exchanges even while
customers keep chatting, so a plan stays the plan that was approved.

Two controls are not kept historically by the app, so they are read as they stand now:
- the time zone: the person's saved zone, else the character's, else India (the rule in memory_card.zone_for);
- whether memory was on: the character's present memory level. A character with memory off is refused.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime

import psycopg
from psycopg.rows import dict_row

from app.companion.jothidar_replay_inventory import CUTOFF, Inventory, ReplayScope, exchange_id_for
from app.companion.jothidar_replay_source import SourceSnapshotError, inventory_from_snapshot
from app.companion.memory_card import zone_for
from app.companion.release_b_engines.contract import Owner

_PEOPLE = """
SELECT u.id::text, u.tenant_id::text, u.external_user_id, u.timezone, u.forgotten_at, u.chat_read_after
FROM public.companion_end_users u
WHERE u.tenant_id::text = %(tenant)s AND EXISTS (
  SELECT 1 FROM public.companion_conversations c
  WHERE c.end_user_id = u.id AND c.tenant_id = u.tenant_id AND c.companion_id::text = %(agent)s)
ORDER BY u.id"""
_CONVERSATIONS = """
SELECT c.id::text, c.tenant_id::text, c.companion_id::text, c.end_user_id::text,
       c.message_count - (SELECT count(*) FROM public.companion_messages m
                          WHERE m.conversation_id = c.id AND m.created_at > %(through)s)::int AS message_count
FROM public.companion_conversations c
WHERE c.tenant_id::text = %(tenant)s AND c.companion_id::text = %(agent)s ORDER BY c.id"""
_MESSAGES = """
SELECT id::text, conversation_id::text, end_user_id::text, tenant_id::text, companion_id::text, role, created_at,
       CASE WHEN role = 'user' AND created_at >= %(cutoff)s THEN content ELSE '' END AS content
FROM public.companion_messages
WHERE tenant_id::text = %(tenant)s AND companion_id::text = %(agent)s AND created_at <= %(through)s
ORDER BY created_at, id"""
_STILL_THERE = """
SELECT m.id::text, m.conversation_id::text AS chat, m.end_user_id::text AS person, m.content
FROM public.companion_messages m JOIN public.companion_end_users u ON u.id = m.end_user_id AND u.tenant_id = m.tenant_id
WHERE m.tenant_id::text = %(tenant)s AND m.companion_id::text = %(agent)s AND m.end_user_id::text = ANY(%(people)s)
  AND m.role = 'user' AND m.created_at >= %(cutoff)s AND u.forgotten_at IS NULL
  AND (u.chat_read_after IS NULL OR m.created_at > u.chat_read_after)"""
# Changes when a chat is deleted, a person is forgotten or a character's memory is switched, but not when somebody
# simply sends another message after the watermark.
_REVISION = """
SELECT md5(concat_ws('|',
  (SELECT string_agg(concat_ws(',', u.id, u.forgotten_at, u.chat_read_after), ';' ORDER BY u.id)
     FROM public.companion_end_users u WHERE u.tenant_id::text = %(tenant)s AND EXISTS (
       SELECT 1 FROM public.companion_messages m WHERE m.end_user_id = u.id AND m.tenant_id = u.tenant_id
         AND m.companion_id::text = %(agent)s AND m.created_at <= %(through)s)),
  (SELECT string_agg(concat_ws(',', id, md5(content)), ';' ORDER BY id) FROM public.companion_messages
     WHERE tenant_id::text = %(tenant)s AND companion_id::text = %(agent)s AND created_at <= %(through)s),
  (SELECT memory_level::text FROM public.companions
     WHERE tenant_id::text = %(tenant)s AND id::text = %(agent)s))) AS revision"""


# One zone under two names. A phone that starts sending the new name must not look like changed source data.
_SAME_ZONE = {"Asia/Calcutta": "Asia/Kolkata"}


def open_source(dsn: str) -> psycopg.Connection:
    """The chats' database. The connection is read-only from its first statement."""
    connection = psycopg.connect(dsn, connect_timeout=10, prepare_threshold=None, row_factory=dict_row,
                                 application_name="jothidar-replay-read-only")
    connection.read_only = True
    connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
    return connection


@contextmanager
def _all_rows(connection: psycopg.Connection):
    """One read. If the login may not see every row, Postgres raises instead of hiding them: a hidden message would
    look like a deleted one."""
    with connection.transaction():
        connection.execute("SET LOCAL row_security = off")
        yield


def _parameters(scope: ReplayScope, through: datetime | None = None) -> dict:
    return {"tenant": scope.tenant_id, "agent": scope.agent_id, "cutoff": CUTOFF, "through": through}


def control_revision(connection: psycopg.Connection, scope: ReplayScope, through: datetime) -> str:
    """A fingerprint of everything that decides whether a chat may still be replayed."""
    with _all_rows(connection):
        return connection.execute(_REVISION, _parameters(scope, through)).fetchone()["revision"]


def _iso(rows: list[dict], *columns: str) -> list[dict]:
    return [{**row, **{name: row[name].isoformat() if row[name] else None for name in columns}} for row in rows]


def read_snapshot(connection: psycopg.Connection, scope: ReplayScope, through: datetime | None = None) -> dict:
    """The snapshot inventory_from_snapshot() checks. Held in memory only; nothing is written to disk."""
    if not connection.read_only:
        raise SourceSnapshotError("source_connection_must_be_read_only")
    with _all_rows(connection):
        now = connection.execute("SELECT now() AS at").fetchone()["at"]
        through = through or now
        if through.utcoffset() is None or through > now:
            raise SourceSnapshotError("invalid_snapshot_moment")
        values = _parameters(scope, through)
        agent = connection.execute(
            "SELECT timezone, memory_level FROM public.companions "
            "WHERE tenant_id::text = %(tenant)s AND id::text = %(agent)s", values).fetchone()
        if agent is None:
            raise SourceSnapshotError("source_character_not_found")
        if (agent["memory_level"] or 1) < 2:      # the app's own rule: 1 is "off", and nothing saved means 1
            raise SourceSnapshotError("source_character_memory_is_off")
        people = connection.execute(_PEOPLE, values).fetchall()
        conversations = connection.execute(_CONVERSATIONS, values).fetchall()
        messages = connection.execute(_MESSAGES, values).fetchall()
        revision = connection.execute(_REVISION, values).fetchone()["revision"]
    zones = {row["id"]: zone_for(agent, row["timezone"]).key for row in people}
    zones = {person: _SAME_ZONE.get(zone, zone) for person, zone in zones.items()}
    controls = [{
        "message_id": row["id"], "tenant_id": row["tenant_id"], "companion_id": row["companion_id"],
        "end_user_id": row["end_user_id"], "memory_allowed_when_said": True, "erased": False,
        "timezone": zones.get(row["end_user_id"]),
    } for row in messages if row["role"] == "user"]
    return {
        "complete": True, "through": through.isoformat(), "control_revision": revision,
        "companion_end_users": _iso(people, "forgotten_at", "chat_read_after"),
        "companion_conversations": conversations,
        "companion_messages": _iso(messages, "created_at"),
        "message_controls": controls,
    }


def read_inventory(connection: psycopg.Connection, scope: ReplayScope, through: datetime | None = None) -> Inventory:
    return inventory_from_snapshot(read_snapshot(connection, scope, through), scope)


def messages_still_there(connection: psycopg.Connection, scope: ReplayScope, people: list[str]) -> dict[str, str]:
    """What these people have said and not deleted, as of now: exchange id → text.

    It looks at each message alone. One odd chat, a deleted character or memory being off must never stop a deletion
    from being honoured, so none of read_snapshot's checks apply here."""
    with _all_rows(connection):
        rows = connection.execute(_STILL_THERE, {**_parameters(scope), "people": people}).fetchall()
    return {exchange_id_for(Owner(scope.tenant_id, scope.agent_id, row["person"], row["chat"]), row["id"]): row["content"]
            for row in rows}
