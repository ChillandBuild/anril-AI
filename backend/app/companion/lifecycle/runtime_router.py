"""Single active engine router, memory pause tracker, timing planner, and local small-talk router.

Enforces Decisions 06, 07, 14, and 15:
- Single active engine per agent (`mem0_oss` | `card`).
- Rejects legacy `mem0` token everywhere via `config_catalog.validate_engine_token`.
- Prevents duplicate legacy work across ALL entry points:
  `reply`, `sweep`, `audit`, `catch_up`, `playground_manual_save`.
- Emergency off switch stops extraction, embedding, writing, and long-term retrieval
  WITHOUT activating any legacy writer, while preserving stored memories and keeping
  deletion/expiry active.
- `memory_enabled=False` stops extraction, embedding, writing, and long-term retrieval;
  re-enabling resumes cleanly with NO rebuild and NO retroactive ingestion of off-period chats.
- Mem0 defaults to `per_exchange` ordered pairs; optional batching changes submission timing only,
  with zero silent classifier calls.
- Local small-talk router is OFF by default and makes ZERO classifier model calls.
"""

from __future__ import annotations

import os
import re
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from app.companion import config_catalog as catalog
from app.companion import release_b_pg
from app.companion.agent_config import EffectiveConfig

EntryPoint = Literal["reply", "sweep", "audit", "catch_up", "playground_manual_save"]
ENTRY_POINTS: tuple[EntryPoint, ...] = (
    "reply",
    "sweep",
    "audit",
    "catch_up",
    "playground_manual_save",
)
EMERGENCY_OFF_ENV = "ANRIL_EMERGENCY_MEMORY_OFF"

FlushIntent = Literal["remember", "correction", "deletion"]


def _ensure_aware(dt: datetime) -> datetime:
    if dt.utcoffset() is None:
        raise ValueError("Timezone-aware datetime is required")
    return dt.astimezone(timezone.utc)


def emergency_memory_off_enabled() -> bool:
    """Global emergency kill switch; never falls back to a legacy writer."""
    return os.getenv(EMERGENCY_OFF_ENV, "").strip().lower() in ("1", "true", "yes", "on")


# --- Local Small-Talk Router (OFF by default, ZERO classifier model calls) ---

# Strictly curated pure greetings, thanks, and pleasantries (English, Tanglish, Tamil).
_PURE_SMALL_TALK_PHRASES: frozenset[str] = frozenset({
    "hi",
    "hello",
    "hey",
    "hii",
    "hai",
    "hi there",
    "hello there",
    "hey there",
    "good morning",
    "good afternoon",
    "good evening",
    "good night",
    "gm",
    "gn",
    "vanakkam",
    "vanakam",
    "வணக்கம்",
    "காலை வணக்கம்",
    "மாலை வணக்கம்",
    "இரவு வணக்கம்",
    "thanks",
    "thank you",
    "thank u",
    "thanks a lot",
    "thank you so much",
    "many thanks",
    "thx",
    "ty",
    "nandri",
    "romba nandri",
    "நன்றி",
    "ரொம்ப நன்றி",
    "bye",
    "goodbye",
    "good bye",
    "see you",
    "see you later",
    "take care",
    "have a nice day",
    "have a great day",
    "ok thanks",
    "okay thanks",
    "ok thank you",
    "okay thank you",
    "போயிட்டு வரேன்",
})

_NON_SMALL_TALK_KEYWORDS = re.compile(
    r"\b("
    r"remember|forget|delete|erase|remove|stop mentioning|don'?t mention|dont mention|"
    r"wrong|actually|correction|corrected|change|changed|update|updated|moved|move|"
    r"book|booking|appointment|schedule|reschedule|cancel|price|cost|pay|payment|refund|"
    r"name|birthday|age|wife|husband|son|daughter|mom|dad|mother|father|sister|brother|friend|"
    r"earlier|last time|before|yesterday|tomorrow|next week|next month|"
    r"hurt|harm|suicide|kill|die|emergency|help|pain|sick|hospital|doctor|bleeding|abuse|danger|"
    r"legal|police|lawyer|scam|fraud|password|otp"
    r")\b"
    r"|ஞாபகம்|மறந்து|நீக்கு|தப்பு|மாத்தி|அழி|வலி|மருத்துவமனை|தற்கொலை|உதவி",
    re.IGNORECASE,
)

_PUNCT_STRIP_RE = re.compile(r"[\s!.,~]+")


@dataclass(frozen=True)
class SmallTalkDecision:
    use_small_talk: bool
    selected_model_id: str | None
    reason: str
    classifier_model_calls: int = 0


def route_small_talk(
    message: str,
    *,
    enabled: bool,
    primary_model_id: str | None,
    small_talk_model_id: str | None,
) -> SmallTalkDecision:
    """Route ONLY unambiguous pure greetings/thanks/pleasantries to small_talk_model_id.

    Zero classifier model calls. Ambiguous, memory-dependent, sensitive, correction,
    deletion, question, or safety-related turns ALWAYS stay on the primary model.
    """
    if not enabled or not small_talk_model_id:
        return SmallTalkDecision(False, primary_model_id, "small_talk_disabled")

    raw = (message or "").strip()
    if not raw:
        return SmallTalkDecision(False, primary_model_id, "empty_or_ambiguous")
    if "?" in raw or any(ch.isdigit() for ch in raw):
        return SmallTalkDecision(False, primary_model_id, "question_or_numeric")
    if _NON_SMALL_TALK_KEYWORDS.search(raw):
        return SmallTalkDecision(False, primary_model_id, "protected_or_memory_keyword")

    normalized = _PUNCT_STRIP_RE.sub(" ", raw.lower()).strip()
    if len(normalized) > 48 or len(normalized.split()) > 6:
        return SmallTalkDecision(False, primary_model_id, "too_long_or_ambiguous")
    if normalized in _PURE_SMALL_TALK_PHRASES:
        return SmallTalkDecision(True, small_talk_model_id, "pure_pleasantry")
    return SmallTalkDecision(False, primary_model_id, "ambiguous_stay_primary")


# --- Memory Pause Window Tracker (no retroactive ingestion after re-enable) ---

class MemoryPauseTracker:
    """SQLite-backed tracker of per-agent memory off-periods.

    Survives restarts when given a file path. When memory is disabled and later
    re-enabled, chats from `[paused_at, resumed_at)` are never retroactively ingested
    and no rebuild is triggered.
    """

    def __init__(self, path: "str | Path | release_b_pg.PgTarget" = ":memory:"):
        self._lock = threading.RLock()
        self._pg = isinstance(path, release_b_pg.PgTarget)
        if self._pg:
            # Postgres: the table comes from DRAFT_release_b_postgres_40_lifecycle.sql, nothing is created here.
            self._db = self._conn = release_b_pg.open_db(path)
            return
        release_b_pg.require_local_allowed("MemoryPauseTracker")
        if str(path) == ":memory:":
            self._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        else:
            p = Path(path)
            p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(p), check_same_thread=False, isolation_level=None)
            try:
                p.chmod(0o600)
            except OSError:
                pass
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(
            """
            PRAGMA secure_delete = ON;
            CREATE TABLE IF NOT EXISTS memory_pause_windows (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tenant_id TEXT NOT NULL,
                agent_id TEXT NOT NULL,
                paused_at TEXT NOT NULL,
                resumed_at TEXT,
                reason TEXT NOT NULL DEFAULT 'memory_disabled'
            );
            CREATE INDEX IF NOT EXISTS idx_pause_agent
                ON memory_pause_windows (tenant_id, agent_id, paused_at);
            """
        )

    @contextmanager
    def _tx(self, tenant: str | None = None, lock: str | None = None):
        """One write transaction. SQLite: BEGIN IMMEDIATE. Postgres: a real transaction, tenant-scoped by RLS."""
        if self._pg:
            with self._db.tx(tenant=tenant, lock=lock) as tx:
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

    def _read(self, sql: str, params: tuple, tenant: str):
        if self._pg:
            with self._db.tx(tenant=tenant) as tx:
                return tx.execute(sql, params).fetchall()
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def close(self) -> None:
        if self._pg:
            return   # the pool is shared by every Release B store; its owner closes it
        with self._lock:
            self._conn.close()

    def record_pause(
        self,
        tenant_id: str,
        agent_id: str,
        paused_at: datetime,
        *,
        reason: str = "memory_disabled",
    ) -> None:
        ts = _ensure_aware(paused_at).isoformat()
        with self._tx(tenant_id) as conn:
            if self._pg:
                # One open window per agent is a unique index: two servers pausing at once make exactly one.
                conn.execute(
                    "INSERT INTO memory_pause_windows (tenant_id, agent_id, paused_at, reason) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT (tenant_id, agent_id) WHERE resumed_at IS NULL DO NOTHING",
                    (tenant_id, agent_id, ts, reason),
                )
                return
            open_row = conn.execute(
                "SELECT id FROM memory_pause_windows WHERE tenant_id=? AND agent_id=? AND resumed_at IS NULL",
                (tenant_id, agent_id),
            ).fetchone()
            if open_row is None:
                conn.execute(
                    "INSERT INTO memory_pause_windows (tenant_id, agent_id, paused_at, reason) VALUES (?, ?, ?, ?)",
                    (tenant_id, agent_id, ts, reason),
                )

    def record_resume(self, tenant_id: str, agent_id: str, resumed_at: datetime) -> dict:
        """Close the active pause window. Explicitly returns rebuild_required=False."""
        ts = _ensure_aware(resumed_at).isoformat()
        with self._tx(tenant_id) as conn:
            row = conn.execute(
                "SELECT id, paused_at FROM memory_pause_windows WHERE tenant_id=? AND agent_id=? AND resumed_at IS NULL"
                + (" FOR UPDATE" if self._pg else ""),
                (tenant_id, agent_id),
            ).fetchone()
            if row is not None:
                conn.execute(
                    "UPDATE memory_pause_windows SET resumed_at=? WHERE id=?",
                    (ts, row["id"]),
                )
        return {
            "tenant_id": tenant_id,
            "agent_id": agent_id,
            "resumed_at": ts,
            "rebuild_required": False,
            "retroactive_ingestion": False,
        }

    def is_in_off_period(self, tenant_id: str, agent_id: str, message_at: datetime) -> bool:
        target = _ensure_aware(message_at)
        rows = self._read(
            "SELECT paused_at, resumed_at FROM memory_pause_windows WHERE tenant_id=? AND agent_id=?",
            (tenant_id, agent_id), tenant_id)
        for row in rows:
            start = _ensure_aware(datetime.fromisoformat(row["paused_at"]))
            end = _ensure_aware(datetime.fromisoformat(row["resumed_at"])) if row["resumed_at"] else None
            if end is None and target >= start:
                return True
            if end is not None and start <= target < end:
                return True
        return False

    def list_windows(self, tenant_id: str, agent_id: str) -> list[dict]:
        rows = self._read(
            "SELECT paused_at, resumed_at, reason FROM memory_pause_windows WHERE tenant_id=? AND agent_id=? ORDER BY id ASC",
            (tenant_id, agent_id), tenant_id)
        return [dict(r) for r in rows]


# --- Ordered Pair Submission Buffer (Mem0 per_exchange / batch) ---

@dataclass(frozen=True)
class PendingExchange:
    turn_seq: int
    user_message: str
    assistant_message: str
    observation_at: datetime
    timezone: str


@dataclass
class PairBuffer:
    """Orders exchange pairs strictly by `turn_seq` and plans batch flushes without classifiers."""

    timing_mode: Literal["per_exchange", "batch", "hybrid_batch"] = "per_exchange"
    batch_size: int | None = None
    inactivity_seconds: int | None = None
    max_delay_seconds: int | None = None
    _items: list[PendingExchange] = field(default_factory=list)

    def add(self, exchange: PendingExchange) -> None:
        _ensure_aware(exchange.observation_at)
        self._items.append(exchange)
        self._items.sort(key=lambda e: e.turn_seq)

    def pending(self) -> tuple[PendingExchange, ...]:
        return tuple(self._items)

    def should_flush(
        self,
        *,
        now: datetime,
        latest_user_message: str = "",
        engine: str = "mem0_oss",
    ) -> tuple[bool, str | None]:
        if not self._items:
            return False, None
        now_utc = _ensure_aware(now)
        if self.timing_mode == "per_exchange":
            return True, "per_exchange"
        if self.batch_size is not None and len(self._items) >= self.batch_size:
            return True, "batch_size"
        oldest = _ensure_aware(self._items[0].observation_at)
        newest = _ensure_aware(self._items[-1].observation_at)
        if self.max_delay_seconds is not None and (now_utc - oldest).total_seconds() >= self.max_delay_seconds:
            return True, "max_delay"
        if self.inactivity_seconds is not None and (now_utc - newest).total_seconds() >= self.inactivity_seconds:
            return True, "inactivity"
        return False, None

    def flush(self, *, keep_context_count: int = 0) -> tuple[PendingExchange, ...]:
        """Return ordered exchanges to submit; optionally preserve trailing pending context."""
        ordered = tuple(sorted(self._items, key=lambda e: e.turn_seq))
        if keep_context_count > 0:
            self._items = list(ordered[-keep_context_count:])
        else:
            self._items.clear()
        return ordered


# --- Single Active Engine Router ---

@dataclass(frozen=True)
class DispatchDecision:
    allowed: bool
    entry_point: EntryPoint
    active_engine: str
    run_legacy_writer: bool
    run_mem0_writer: bool
    run_extraction: bool
    run_embedding: bool
    run_long_term_retrieval: bool
    allow_deletion_and_expiry: bool
    preserve_stored_memories: bool
    skip_reason: str | None
    timing_mode: str
    writer_plan: tuple[str, ...]
    flush_immediately: bool
    preserve_pending_context: bool
    flush_intent: FlushIntent | None
    selected_reply_model_id: str | None
    small_talk_decision: SmallTalkDecision | None
    classifier_model_calls: int = 0
    rebuild_required: bool = False


class EngineRouter:
    """Routes every memory entry point to at most ONE active engine."""

    def __init__(self, pause_tracker: MemoryPauseTracker | None = None):
        self.pause_tracker = pause_tracker or MemoryPauseTracker()

    def route(
        self,
        config: EffectiveConfig,
        *,
        entry_point: EntryPoint,
        message_text: str = "",
        message_at: datetime | None = None,
        emergency_off: bool | None = None,
    ) -> DispatchDecision:
        if entry_point not in ENTRY_POINTS:
            raise ValueError(f"Unknown entry point: {entry_point!r}")

        engine = catalog.validate_engine_token(config.engine, allow_legacy=True)
        is_legacy = engine in catalog.LEGACY_ENGINES
        is_mem0 = engine == "mem0_oss"

        # Default timing per Decision 07
        raw_timing = config.extraction_timing or {}
        if is_mem0:
            timing_mode = raw_timing.get("mode") or "per_exchange"
            if timing_mode not in ("per_exchange", "batch"):
                timing_mode = "per_exchange"
        else:
            timing_mode = raw_timing.get("mode") or "legacy"

        # Writer plan (Decision 06): single writer only
        if config.writer_model_id:
            writer_plan = (config.writer_model_id,)
        else:
            writer_plan = ()

        # Small-talk routing only applies to reply entry point (Decision 15)
        small_talk: SmallTalkDecision | None = None
        selected_reply = config.reply_model_id
        if entry_point == "reply":
            small_talk = route_small_talk(
                message_text,
                enabled=config.small_talk_enabled,
                primary_model_id=config.reply_model_id,
                small_talk_model_id=config.small_talk_model_id,
            )
            selected_reply = small_talk.selected_model_id

        kill_active = emergency_memory_off_enabled() if emergency_off is None else emergency_off
        if kill_active:
            return DispatchDecision(
                allowed=False,
                entry_point=entry_point,
                active_engine=engine,
                run_legacy_writer=False,
                run_mem0_writer=False,
                run_extraction=False,
                run_embedding=False,
                run_long_term_retrieval=False,
                allow_deletion_and_expiry=True,
                preserve_stored_memories=True,
                skip_reason="emergency_off",
                timing_mode=timing_mode,
                writer_plan=(),
                flush_immediately=False,
                preserve_pending_context=True,
                flush_intent=None,
                selected_reply_model_id=selected_reply,
                small_talk_decision=small_talk,
                classifier_model_calls=0,
            )

        if not config.memory_enabled:
            return DispatchDecision(
                allowed=False,
                entry_point=entry_point,
                active_engine=engine,
                run_legacy_writer=False,
                run_mem0_writer=False,
                run_extraction=False,
                run_embedding=False,
                run_long_term_retrieval=False,
                allow_deletion_and_expiry=True,
                preserve_stored_memories=True,
                skip_reason="memory_disabled",
                timing_mode=timing_mode,
                writer_plan=(),
                flush_immediately=False,
                preserve_pending_context=True,
                flush_intent=None,
                selected_reply_model_id=selected_reply,
                small_talk_decision=small_talk,
                classifier_model_calls=0,
            )

        # Prevent retroactive ingestion of messages created while memory was paused.
        if message_at is not None and entry_point in ("sweep", "audit", "catch_up", "playground_manual_save", "reply"):
            if self.pause_tracker.is_in_off_period(config.tenant_id, config.agent_id, message_at):
                return DispatchDecision(
                    allowed=False,
                    entry_point=entry_point,
                    active_engine=engine,
                    run_legacy_writer=False,
                    run_mem0_writer=False,
                    run_extraction=False,
                    run_embedding=False,
                    run_long_term_retrieval=False,
                    allow_deletion_and_expiry=True,
                    preserve_stored_memories=True,
                    skip_reason="message_in_off_period",
                    timing_mode=timing_mode,
                    writer_plan=(),
                    flush_immediately=False,
                    preserve_pending_context=True,
                    flush_intent=None,
                    selected_reply_model_id=selected_reply,
                    small_talk_decision=small_talk,
                    classifier_model_calls=0,
                )

        if not config.dispatch_allowed or config.mode == "configuration_required":
            return DispatchDecision(
                allowed=False,
                entry_point=entry_point,
                active_engine=engine,
                run_legacy_writer=False,
                run_mem0_writer=False,
                run_extraction=False,
                run_embedding=False,
                run_long_term_retrieval=False,
                allow_deletion_and_expiry=True,
                preserve_stored_memories=True,
                skip_reason="dispatch_blocked",
                timing_mode=timing_mode,
                writer_plan=(),
                flush_immediately=False,
                preserve_pending_context=True,
                flush_intent=None,
                selected_reply_model_id=selected_reply,
                small_talk_decision=small_talk,
                classifier_model_calls=0,
            )

        flush_immediately = False
        flush_intent: FlushIntent | None = None
        preserve_pending = False
        if entry_point == "playground_manual_save":
            flush_immediately = True

        # Active single-engine dispatch: NEVER run legacy alongside mem0_oss!
        return DispatchDecision(
            allowed=True,
            entry_point=entry_point,
            active_engine=engine,
            run_legacy_writer=is_legacy,
            run_mem0_writer=is_mem0,
            run_extraction=True,
            run_embedding=not is_legacy,
            run_long_term_retrieval=True,
            allow_deletion_and_expiry=True,
            preserve_stored_memories=True,
            skip_reason=None,
            timing_mode=timing_mode,
            writer_plan=writer_plan,
            flush_immediately=flush_immediately,
            preserve_pending_context=preserve_pending,
            flush_intent=flush_intent,
            selected_reply_model_id=selected_reply,
            small_talk_decision=small_talk,
            classifier_model_calls=0,
        )
