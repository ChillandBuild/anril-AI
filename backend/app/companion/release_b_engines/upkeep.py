"""Growing-memory upkeep (24 Dec plan): Mem0 only ever adds cards, so a long-time person's memory keeps growing
and search gets worse. This module keeps it small without touching how Mem0 saves:

- UpkeepStore, our own SQLite file next to the other Release B stores, holds a "hide after" moment per card and
  an archive of cards taken out of search. Mem0's own expiration_date is not used: Mem0 hides expired cards
  from list_records too, so a forget request could never reach them, and stamping one card needs a paid
  re-embed. Here an expired card stays visible to forget and erase until the next tidy-up archives it.
- parse_plan / build_messages / tidy_cards: the weekly tidy-up. One writer call per person reads the cards
  (numbered, record ids never sent), gives dated events an end date, names cards a newer card contradicts,
  and, for people with many cards, merges repeats. Every removed card is archived first, then deleted at
  engine level (no forget marker: the person did not ask to forget it). The cards are read again after the
  writer answers, so a forget that landed meanwhile wins over the plan.

Archived cards are kept, except that every forget and erase path clears them (service.py wiring), including
the originals behind a merged card that is forgotten later (merged_into).
Example: "Exam on 10 March" -> dated 2026-03-10 -> hidden from recall after that day in the person's zone ->
archived and deleted on the next tidy-up; "Lives in Chennai" + newer "Moved to Coimbatore" -> the Chennai card
is archived as superseded.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from app.companion import release_b_pg
from app.companion.lifecycle.forgetting import hash_content, hash_ref
from app.companion.memory_v3.memory_rules import SLOT_KEY, text_key
from app.companion.release_b_engines.contract import Owner, RecordView

TIDY_EVERY_SECONDS = 7 * 86400   # once a week per person, only after they chatted since the last run
RETRY_SECONDS = 3600             # a failed tidy-up is tried again an hour later...
MAX_FAILURES = 3                 # ...at most this many times a week, so a stuck person cannot keep paying
MERGE_FROM_CARDS = 80            # merges are offered only above this many cards (dates and retirements always)
MAX_PROMPT_CARDS = 400           # newest cards first; the rest wait for a later run
MAX_MERGED_CHARS = 400
MERGE_WINDOW_DAYS = 7            # only cards learnt this close together merge: the merged card keeps the oldest
                                 # date (retention), so at most a week of newness is given up
MAX_REMOVED_SHARE = 0.6          # a plan removing more than this share of the cards removes none
MAX_OUTPUT_TOKENS = 4000

# (card text, when it was learnt) -> True when a forget or erase covers it (the service checks forget markers)
Blocked = Callable[[str, "datetime | None"], bool]


class TidyFailed(RuntimeError):
    """The tidy-up could not use the writer's answer (cut off, unreadable). Counted as a failure, never 'tidied'."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def learnt_at(value: str | None) -> datetime | None:
    """A card's learnt time with its zone (Mem0 stamps US/Pacific, so strings never compare), else None."""
    try:
        when = datetime.fromisoformat(str(value)) if value else None
    except ValueError:
        return None
    return when if when is not None and when.utcoffset() is not None else None


def _learnt_ts(card: RecordView) -> float:
    when = learnt_at(card.created_at)
    return when.timestamp() if when else 0.0


def end_of_day(day: str, zone: ZoneInfo) -> float:
    """The moment a dated card stops showing: midnight after its last day, in the person's zone."""
    return datetime.combine(date.fromisoformat(day) + timedelta(days=1), dtime(), tzinfo=zone).timestamp()


class UpkeepStore:
    def __init__(self, path: "str | Path | release_b_pg.PgTarget") -> None:
        self._lock = threading.RLock()
        self._pg = isinstance(path, release_b_pg.PgTarget)
        if self._pg:
            # Postgres: the tables come from DRAFT_release_b_postgres_30_queue.sql; nothing is created here.
            self._db = release_b_pg.open_db(path)
            self._conn = self._db                # so code written for a sqlite3 connection still works
            return
        release_b_pg.require_local_allowed("UpkeepStore")
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(p), check_same_thread=False, isolation_level=None, timeout=10)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS rb_card_expiry (
                tenant_id TEXT NOT NULL, agent_id TEXT NOT NULL, user_id TEXT NOT NULL,
                record_id TEXT NOT NULL,
                expires_on TEXT NOT NULL,                     -- the event's last day (YYYY-MM-DD, person's zone)
                expires_at REAL NOT NULL,                     -- midnight after it, as a moment
                PRIMARY KEY (tenant_id, agent_id, user_id, record_id));
            CREATE TABLE IF NOT EXISTS rb_card_archive (
                tenant_id TEXT NOT NULL, agent_id TEXT NOT NULL, user_id TEXT NOT NULL,
                record_id TEXT NOT NULL, text TEXT NOT NULL, content_hash TEXT NOT NULL,
                created_at TEXT,                              -- when the card was learnt
                reason TEXT NOT NULL, run_id TEXT NOT NULL, archived_at REAL NOT NULL,
                merged_into TEXT,                             -- the live card a merge replaced it with
                PRIMARY KEY (tenant_id, agent_id, user_id, record_id));
            CREATE INDEX IF NOT EXISTS rb_card_archive_person ON rb_card_archive(tenant_id, user_id, content_hash);
            CREATE TABLE IF NOT EXISTS rb_tidy_runs (
                tenant_id TEXT NOT NULL, agent_id TEXT NOT NULL, user_id TEXT NOT NULL,
                last_run REAL NOT NULL, failures INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (tenant_id, agent_id, user_id));
        """)

    def close(self) -> None:
        if not self._pg:                         # the Postgres pool is shared by every Release B store
            self._conn.close()

    @contextmanager
    def _tx(self, tenant: str | None = None):
        """One transaction. SQLite: under the store lock with BEGIN IMMEDIATE. Postgres: a real transaction; with
        a tenant, row-level security shows only that tenant's rows."""
        if self._pg:
            with self._db.tx(tenant) as tx:
                yield tx
            return
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    # Every statement of this store starts with the tenant id as its first argument, so that is its RLS scope.
    def _run(self, sql: str, args: tuple = ()) -> int:
        with self._tx(args[0] if args else None) as conn:
            return conn.execute(sql, args).rowcount

    def _rows(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._tx(args[0] if args else None) as conn:
            return conn.execute(sql, args).fetchall()

    @staticmethod
    def _key(owner: Owner) -> tuple[str, str, str]:
        return owner.tenant_id, owner.agent_id, owner.user_id

    # --- dates ---------------------------------------------------------------------------------------------

    def set_expiry(self, owner: Owner, dates: dict[str, str], zone: ZoneInfo) -> None:
        with self._tx(owner.tenant_id) as conn:
            conn.executemany(
                "INSERT INTO rb_card_expiry VALUES (?,?,?,?,?,?) ON CONFLICT(tenant_id, agent_id, user_id, record_id) "
                "DO UPDATE SET expires_on=excluded.expires_on, expires_at=excluded.expires_at",
                [(*self._key(owner), rid, day, end_of_day(day, zone)) for rid, day in dates.items()])

    def expired_ids(self, owner: Owner, now: datetime) -> set[str]:
        return {r["record_id"] for r in self._rows(
            "SELECT record_id FROM rb_card_expiry WHERE tenant_id=? AND agent_id=? AND user_id=? AND expires_at <= ?",
            (*self._key(owner), now.timestamp()))}

    def prune(self, owner: Owner, live_ids: set[str]) -> int:
        """Dates of cards no longer in the engine (forgotten, aged out) go, so recall stops over-asking for them."""
        stale = [r["record_id"] for r in self._rows(
            "SELECT record_id FROM rb_card_expiry WHERE tenant_id=? AND agent_id=? AND user_id=?", self._key(owner))
            if r["record_id"] not in live_ids]
        with self._tx(owner.tenant_id) as conn:
            conn.executemany(
                "DELETE FROM rb_card_expiry WHERE tenant_id=? AND agent_id=? AND user_id=? AND record_id=?",
                [(*self._key(owner), rid) for rid in stale])
        return len(stale)

    # --- archive -------------------------------------------------------------------------------------------

    def archive(self, owner: Owner, cards: list[RecordView], *, reason: str, run_id: str, now: float,
                merged_into: str | None = None) -> None:
        """Keep the cards' text (committed before the caller deletes them from the engine) and drop their dates."""
        rows = [(*self._key(owner), c.record_id, c.text, hash_content(c.text), c.created_at, reason, run_id, now,
                 merged_into) for c in cards]
        with self._tx(owner.tenant_id) as conn:
            conn.executemany(
                "INSERT INTO rb_card_archive VALUES (?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT (tenant_id, agent_id, user_id, record_id) DO UPDATE SET text=excluded.text, "
                "content_hash=excluded.content_hash, created_at=excluded.created_at, reason=excluded.reason, "
                "run_id=excluded.run_id, archived_at=excluded.archived_at, merged_into=excluded.merged_into", rows)
            conn.executemany(
                "DELETE FROM rb_card_expiry WHERE tenant_id=? AND agent_id=? AND user_id=? AND record_id=?",
                [r[:4] for r in rows])

    def archived(self, owner: Owner) -> list[dict[str, Any]]:
        return [dict(r) for r in self._rows(
            "SELECT record_id, text, created_at, reason, run_id, archived_at, merged_into FROM rb_card_archive "
            "WHERE tenant_id=? AND agent_id=? AND user_id=? ORDER BY archived_at, record_id", self._key(owner))]

    # --- forget and erase ----------------------------------------------------------------------------------

    def _delete_rows(self, rows) -> int:
        """Delete these archive rows, then every row merged into them, and so on down (a merge of merges)."""
        n, rows = 0, list(rows)
        with self._tx(rows[0]["tenant_id"] if rows else None) as conn:
            while rows:
                nxt = []
                for r in rows:
                    key = (r["tenant_id"], r["agent_id"], r["user_id"], r["record_id"])
                    n += conn.execute("DELETE FROM rb_card_archive WHERE tenant_id=? AND agent_id=? AND "
                                            "user_id=? AND record_id=?", key).rowcount
                    nxt += conn.execute("SELECT * FROM rb_card_archive WHERE tenant_id=? AND agent_id=? AND "
                                        "user_id=? AND merged_into=?", key).fetchall()
                rows = nxt
        return n

    def _person_rows(self, tenant_id: str, user_id: str) -> list[sqlite3.Row]:
        return self._rows("SELECT * FROM rb_card_archive WHERE tenant_id=? AND user_id=?", (tenant_id, user_id))

    def forget_text(self, tenant_id: str, user_id: str, content_hash: str) -> int:
        """A forgotten fact: its archived copies go too, with every agent (forget markers are per person)."""
        return self._delete_rows([r for r in self._person_rows(tenant_id, user_id) if r["content_hash"] == content_hash])

    def forget_merged(self, owner: Owner, record_ids: set[str]) -> int:
        """Live cards that were forgotten: the archived originals a merge folded into them go with them."""
        return self._delete_rows([{"tenant_id": owner.tenant_id, "agent_id": owner.agent_id,
                                   "user_id": owner.user_id, "record_id": rid} for rid in record_ids])

    def forget_refs(self, tenant_id: str, user_id: str, ref_hashes: set[str]) -> int:
        """A replayed forget marker naming a card by id (hash_ref): that archived card, or the originals of a
        merged card with that id, go."""
        rows = self._person_rows(tenant_id, user_id)
        named = [r for r in rows if hash_ref(r["record_id"]) in ref_hashes]
        merged = [{**dict(r), "record_id": r["merged_into"]} for r in rows
                  if r["merged_into"] and hash_ref(r["merged_into"]) in ref_hashes]
        return self._delete_rows(named + merged)

    def erase(self, tenant_id: str, agent_id: str | None = None, user_id: str | None = None,
              learned_before: str | None = None) -> int:
        """Archive rows and dates of a person, a character or a whole client. With `learned_before` (a replayed
        erase marker's cutoff) only archived cards learnt at or before it go; an unknown date counts as old."""
        where, args = ["tenant_id=?"], [tenant_id]
        if agent_id is not None:
            where.append("agent_id=?"); args.append(agent_id)
        if user_id is not None:
            where.append("user_id=?"); args.append(user_id)
        cond = " AND ".join(where)
        if learned_before is not None:
            cutoff = learnt_at(learned_before)
            return self._delete_rows([r for r in self._rows(f"SELECT * FROM rb_card_archive WHERE {cond}", tuple(args))
                                      if not cutoff or not learnt_at(r["created_at"])
                                      or learnt_at(r["created_at"]) <= cutoff])
        with self._tx(tenant_id) as conn:
            n = conn.execute(f"DELETE FROM rb_card_archive WHERE {cond}", args).rowcount
            n += conn.execute(f"DELETE FROM rb_card_expiry WHERE {cond}", args).rowcount
            conn.execute(f"DELETE FROM rb_tidy_runs WHERE {cond}", args)
        return n

    def expire_before(self, owner: Owner, cutoff: datetime) -> int:
        """Retention: archived cards learnt before the cutoff go, like live ones (an unknown date counts as old)."""
        return self._delete_rows([r for r in self._rows(
            "SELECT * FROM rb_card_archive WHERE tenant_id=? AND agent_id=? AND user_id=?", self._key(owner))
            if not learnt_at(r["created_at"]) or learnt_at(r["created_at"]) < cutoff])

    def unarchive_blocked(self, owner: Owner, cards: list[RecordView], is_blocked: Blocked) -> int:
        """Checked after archiving: a forget that landed while the tidy-up ran wins over the archive copy."""
        return self._delete_rows([{"tenant_id": owner.tenant_id, "agent_id": owner.agent_id,
                                   "user_id": owner.user_id, "record_id": c.record_id}
                                  for c in cards if is_blocked(c.text, learnt_at(c.created_at))])

    # --- run marks -----------------------------------------------------------------------------------------

    def last_run(self, owner: Owner) -> float | None:
        rows = self._rows("SELECT last_run FROM rb_tidy_runs WHERE tenant_id=? AND agent_id=? AND user_id=?",
                          self._key(owner))
        return rows[0]["last_run"] if rows else None

    def failures(self, owner: Owner) -> int:
        rows = self._rows("SELECT failures FROM rb_tidy_runs WHERE tenant_id=? AND agent_id=? AND user_id=?",
                          self._key(owner))
        return rows[0]["failures"] if rows else 0

    def mark_run(self, owner: Owner, at: float) -> None:
        """Done (or nothing to do) for this week: the next turn comes after a week and new chat."""
        self._run("INSERT INTO rb_tidy_runs VALUES (?,?,?,?,0) ON CONFLICT(tenant_id, agent_id, user_id) "
                  "DO UPDATE SET last_run=excluded.last_run, failures=0", (*self._key(owner), at))

    def mark_failure(self, owner: Owner, at: float) -> bool:
        """A failed try: again in an hour, up to MAX_FAILURES a week. True when this one used up the week."""
        n = self.failures(owner) + 1
        if n >= MAX_FAILURES:
            self.mark_run(owner, at)
            return True
        self._run("INSERT INTO rb_tidy_runs VALUES (?,?,?,?,?) ON CONFLICT(tenant_id, agent_id, user_id) "
                  "DO UPDATE SET last_run=excluded.last_run, failures=excluded.failures",
                  (*self._key(owner), at - TIDY_EVERY_SECONDS + RETRY_SECONDS, n))
        return False


# --- the weekly tidy-up ------------------------------------------------------------------------------------

@dataclass
class TidyPlan:
    expire: dict[int, str] = field(default_factory=dict)          # card index (0-based) -> last day
    superseded: set[int] = field(default_factory=set)
    merges: list[tuple[list[int], str]] = field(default_factory=list)
    readable: bool = True


def _prompt_cards(cards: list[RecordView]) -> list[RecordView]:
    """The newest MAX_PROMPT_CARDS, oldest first, so 'newer' reads downwards. Unknown dates count as oldest."""
    newest = sorted(cards, key=_learnt_ts, reverse=True)[:MAX_PROMPT_CARDS]
    return sorted(newest, key=lambda c: (_learnt_ts(c), c.record_id))


_RULES = """You tidy one person's long-term memory cards for a chat companion. Today is {today}.
Each card shows the date it was learnt. Return JSON only, in this shape:
{shape}
Rules:
- expire: only cards about a one-time dated event (an exam, a trip, a wedding, an appointment, a festival).
  "after" is the event's last day as YYYY-MM-DD; work out words like "next month" from the card's learnt date.
  Never date a lasting fact: birth details, family, job, home, habits, health conditions.
- superseded: a card that a NEWER card clearly contradicts about the same thing (where they live, their job,
  whether they are married). Never list the newer card. When unsure, leave it out.
{merge_rule}- Never invent anything. Empty lists are fine."""
_MERGE_RULE = """- merge: only cards that say the same thing again, learnt within {window} days of each other. Write one short card in the same language and script
  as those cards, keeping every concrete detail (names, dates, numbers, places).
"""


def _local_day(card: RecordView, zone: ZoneInfo) -> str:
    when = learnt_at(card.created_at)
    return when.astimezone(zone).date().isoformat() if when else "unknown"


def build_messages(cards: list[RecordView], today: date, *, allow_merge: bool,
                   zone: ZoneInfo = ZoneInfo("UTC")) -> list[dict]:
    """Card dates and today in the person's zone: "exam tomorrow" said at 10:00 IST is dated from the IST day."""
    shape = {"expire": [{"card": 1, "after": "YYYY-MM-DD"}], "superseded": [2]}
    if allow_merge:
        shape["merge"] = [{"cards": [3, 4], "text": "..."}]
    system = _RULES.format(today=today.isoformat(), shape=json.dumps(shape),
                           merge_rule=_MERGE_RULE.format(window=MERGE_WINDOW_DAYS) if allow_merge else "")
    lines = [f"{n}. [{_local_day(c, zone)}] {c.text}" for n, c in enumerate(_prompt_cards(cards), 1)]
    return [{"role": "system", "content": system}, {"role": "user", "content": "Cards:\n" + "\n".join(lines)}]


def _index(value: Any, n: int) -> int | None:
    return value - 1 if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= n else None


def _day(value: Any, today: date) -> str | None:
    try:
        d = date.fromisoformat(value) if isinstance(value, str) and len(value) == 10 else None
    except ValueError:
        return None
    return d.isoformat() if d and date(2000, 1, 1) <= d <= today + timedelta(days=3650) else None


def parse_plan(raw: str, n: int, today: date, *, allow_merge: bool) -> TidyPlan:
    """The writer's answer, checked: numbers in range, real dates, each card in one action only, and no plan
    that would take out (retire, merge away, or date in the past) more than MAX_REMOVED_SHARE of the cards.
    Unreadable: an empty plan with readable=False (the caller counts it as a failure, not a tidy-up)."""
    plan = TidyPlan()
    start = raw.find("{") if isinstance(raw, str) else -1
    try:
        data, _ = json.JSONDecoder().raw_decode(raw[start:]) if start >= 0 else (None, 0)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        plan.readable = False
        return plan
    used: set[int] = set()
    for m in (data.get("merge") if allow_merge and isinstance(data.get("merge"), list) else []):
        idx = [_index(c, n) for c in m.get("cards", [])] if isinstance(m, dict) and isinstance(m.get("cards"), list) else []
        text = m.get("text").strip() if isinstance(m, dict) and isinstance(m.get("text"), str) else ""
        if (len(idx) >= 2 and None not in idx and len(set(idx)) == len(idx) and not used & set(idx)
                and text and len(text) <= MAX_MERGED_CHARS):
            plan.merges.append((idx, text))
            used |= set(idx)
    for c in (data.get("superseded") if isinstance(data.get("superseded"), list) else []):
        i = _index(c, n)
        if i is not None and i not in used:
            plan.superseded.add(i)
            used.add(i)
    for e in (data.get("expire") if isinstance(data.get("expire"), list) else []):
        i = _index(e.get("card"), n) if isinstance(e, dict) else None
        day = _day(e.get("after"), today) if isinstance(e, dict) else None
        if i is not None and day and i not in used:
            plan.expire[i] = day
    # every dated card leaves sooner or later (a date of today hides it tonight), so all of them count
    if len(plan.superseded) + sum(len(i) for i, _t in plan.merges) + len(plan.expire) > MAX_REMOVED_SHARE * n:
        plan.superseded, plan.merges, plan.expire = set(), [], {}
    return plan


def _remove(engine, owner: Owner, upkeep: UpkeepStore, cards: list[RecordView], *, reason: str, run_id: str,
            now: float, is_blocked: Blocked, merged_into: str | None = None) -> None:
    """Archive (committed) first, then delete at engine level; anything still there afterwards stops the run."""
    if not cards:
        return
    upkeep.archive(owner, cards, reason=reason, run_id=run_id, now=now, merged_into=merged_into)
    upkeep.unarchive_blocked(owner, cards, is_blocked)
    ids = [c.record_id for c in cards]
    for rid in ids:
        engine.forget_one(owner, rid)
    if not engine.verify_absent(owner, ids):
        raise RuntimeError("A tidied memory is still there after deleting it")


def retire_replaced(engine, owner: Owner, upkeep: UpkeepStore, *, run_id: str, now: float,
                    is_blocked: Blocked) -> int:
    """Where two memories cannot both be true, the one the person said last stays; the other is archived.

    Two memories clash when they hold the same one-value fact, or when the writer named one as no longer true. Looks
    at everything the person has, so running it again changes nothing and a pass missed by a crash is caught up.
    Two memories said in the same message never retire each other."""
    cards = engine.list_records(owner)
    said = {c.record_id: at for c in cards if (at := learnt_at(c.said_at or c.created_at)) is not None}
    dated = [c for c in cards if c.record_id in said]
    by_text: dict[str, list[RecordView]] = {}
    for c in dated:
        by_text.setdefault(text_key(c.text), []).append(c)
    clashes = [(a, b) for a in dated if a.slot for b in dated if b.slot == a.slot]
    clashes += [(a, b) for a in dated for key in a.replaces for b in by_text.get(key, ())]
    clashes += [(a, b) for a in dated for key in a.loses_to for b in by_text.get(key, ())
                if said[a.record_id] < said[b.record_id]]
    old = {min(pair, key=lambda c: said[c.record_id]).record_id for pair in clashes
           if said[pair[0].record_id] != said[pair[1].record_id]}
    _remove(engine, owner, upkeep, [c for c in cards if c.record_id in old], reason="superseded", run_id=run_id,
            now=now, is_blocked=is_blocked)
    return len(old)


def tidy_cards(engine, owner: Owner, cards: list[RecordView], *, calls, model_id: str, upkeep: UpkeepStore,
               is_blocked: Blocked, now: datetime, zone: ZoneInfo, run_id: str, allow_merge: bool) -> dict[str, int]:
    """One person's tidy-up. Cards whose date has passed go first (no model needed). Then one writer call; a
    refused, cut-off or unreadable answer raises before anything else changes. Then the cards are read again:
    an action whose cards were forgotten (or deleted) while the writer ran is dropped, and a merged card is
    removed again if its originals were forgotten meanwhile. Merges need the engine's direct import (Mem0)."""
    at, today = now.timestamp(), now.astimezone(zone).date()
    report = {"expired": 0, "dated": 0, "superseded": 0, "merged": 0, "archived": 0, "skipped": 0,
              "merge_failed": 0}
    upkeep.prune(owner, {c.record_id for c in cards})
    due = upkeep.expired_ids(owner, now)
    over = [c for c in cards if c.record_id in due]
    _remove(engine, owner, upkeep, over, reason="expired", run_id=run_id, now=at, is_blocked=is_blocked)
    shown = _prompt_cards([c for c in cards if c.record_id not in due])
    report.update(expired=len(over), archived=len(over))
    if not shown:   # nothing left to read: no paid call
        return report
    allow_merge = allow_merge and hasattr(engine, "import_records")
    reply = calls.write(build_messages(shown, today, allow_merge=allow_merge, zone=zone), model_id=model_id,
                        idempotency_key=f"tidy:{run_id}", max_output_tokens=MAX_OUTPUT_TOKENS, json_mode=True,
                        writer_role="single")
    if reply.truncated:
        raise TidyFailed("writer_truncated")
    plan = parse_plan(reply.text, len(shown), today, allow_merge=allow_merge)
    if not plan.readable:
        raise TidyFailed("plan_unreadable")

    def current() -> set[int]:
        live = {r.record_id for r in engine.list_records(owner)}
        return {i for i, c in enumerate(shown)
                if c.record_id in live and not is_blocked(c.text, learnt_at(c.created_at))}

    ok = current()
    report["skipped"] = sum(i not in ok for i in [*plan.expire, *plan.superseded, *(j for m, _t in plan.merges for j in m)])
    future = {shown[i].record_id: day for i, day in plan.expire.items() if i in ok and day >= today.isoformat()}
    upkeep.set_expiry(owner, future, zone)
    past = [shown[i] for i, day in plan.expire.items() if i in ok and day < today.isoformat()]
    retired = [shown[i] for i in sorted(plan.superseded) if i in ok]
    _remove(engine, owner, upkeep, past, reason="expired", run_id=run_id, now=at, is_blocked=is_blocked)
    _remove(engine, owner, upkeep, retired, reason="superseded", run_id=run_id, now=at, is_blocked=is_blocked)
    report.update(dated=len(future), expired=len(over) + len(past), superseded=len(retired),
                  archived=len(over) + len(past) + len(retired))

    for k, (idx, text) in enumerate(plan.merges, 1):
        originals = [shown[i] for i in idx]
        # the oldest date: retention (memory_days) then removes the merged card no later than its oldest part
        oldest = min(originals, key=_learnt_ts).created_at
        times = [_learnt_ts(c) for c in originals]
        if min(times) == 0.0 or max(times) - min(times) > MERGE_WINDOW_DAYS * 86400:
            report["skipped"] += 1   # far apart (or undated): merging would date the newer detail as old
            continue
        if not set(idx) <= ok or is_blocked(text, learnt_at(oldest)):
            report["skipped"] += 1   # an original was forgotten meanwhile, or the merged text itself is blocked
            continue
        src = f"tidy-{run_id}-{k}"
        shared_slots = {c.slot for c in originals}
        merged_meta = {SLOT_KEY: next(iter(shared_slots))} if len(shared_slots) == 1 and next(iter(shared_slots)) else None
        record: dict[str, Any] = {"source_record_id": src, "text": text, "created_at": oldest}
        if merged_meta is not None:
            record["metadata"] = merged_meta
        got = engine.import_records(owner, [record], migration_id=f"tidy-{run_id}", calls=calls)
        new_id = next((str(r.get("id")) for r in got.get("imported", []) + got.get("already_imported", [])
                       if r.get("source_record_id") == src and r.get("id")), None)
        if new_id is None:
            report["merge_failed"] += 1   # the originals stay; shown on the lab event apart from forget skips
            continue
        if not set(idx) <= current() or is_blocked(text, learnt_at(oldest)):
            # a forget or erase landed during the import: the merged card must not outlive it
            engine.forget_one(owner, new_id)
            if not engine.verify_absent(owner, [new_id]):
                raise RuntimeError("A merged memory is still there after a forget during the tidy-up")
            report["skipped"] += 1
            continue
        _remove(engine, owner, upkeep, originals, reason="merged", run_id=run_id, now=at, is_blocked=is_blocked,
                merged_into=new_id)
        if any(is_blocked(c.text, learnt_at(c.created_at)) for c in originals):
            # checked after the write: a forget marker made in between still takes the merged card with it
            engine.forget_one(owner, new_id)
            upkeep.forget_merged(owner, {new_id})
            report["skipped"] += 1
            continue
        report["merged"] += 1
        report["archived"] += len(originals)
    return report
