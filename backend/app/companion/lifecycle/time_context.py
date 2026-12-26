"""Temporal context, relative-date anchoring, visit-vs-move semantics, and latest-version reranking.

Reuses `app.companion.reply_clock.reply_clock` for calendar grounding.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from app.companion.reply_clock import reply_clock

TemporalKind = Literal["current_fact", "history", "future_plan", "temporary_visit"]
Certainty = Literal["exact", "approximate", "uncertain"]
RecordStatus = Literal["active", "superseded", "completed"]


def _require_aware(dt: datetime) -> datetime:
    if dt.utcoffset() is None:
        raise ValueError("Timezone-aware datetime is required")
    return dt


def build_reply_clock_for_message(observation_at: datetime, timezone: str) -> str:
    """Render reply clock anchored to the original message timestamp and timezone."""
    _require_aware(observation_at)
    return reply_clock(observation_at, timezone)


def _add_months(day: date, months: int) -> date:
    total = day.month - 1 + months
    year = day.year + total // 12
    month = total % 12 + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(day.day, last_day))


def _month_bounds(year: int, month: int) -> tuple[date, date]:
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last_day)


# Ordered most-specific first so "day after tomorrow" matches before "tomorrow".
_RELATIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "day_after_tomorrow",
        re.compile(r"\b(day after tomorrow|naalai marunaal|marunaal)\b|நாளை மறுநாள்|மறுநாள்", re.IGNORECASE),
    ),
    (
        "tomorrow",
        re.compile(r"\b(tomorrow|tmrw|naalai|nalai|naalaikku|nalaikku)\b|நாளைக்கு|நாளை", re.IGNORECASE),
    ),
    (
        "yesterday",
        re.compile(r"\b(yesterday|nethu|netru)\b|நேற்று|நேத்து", re.IGNORECASE),
    ),
    (
        "today",
        re.compile(r"\b(today|iniki|innaiku|inniku)\b|இன்னைக்கு|இன்று", re.IGNORECASE),
    ),
    (
        "next_week",
        re.compile(r"\b(next week|adutha vaaram|adutha varam)\b|அடுத்த வாரம்", re.IGNORECASE),
    ),
    (
        "this_week",
        re.compile(r"\b(this week|indha vaaram|indha varam)\b|இந்த வாரம்", re.IGNORECASE),
    ),
    (
        "next_month",
        re.compile(r"\b(next month|adutha maasam|adutha masam|adutha maatham)\b|அடுத்த மாதம்|அடுத்த மாசம்", re.IGNORECASE),
    ),
    (
        "last_month",
        re.compile(r"\b(last month|pona maasam|pona masam)\b|கடந்த மாதம்|போன மாசம்", re.IGNORECASE),
    ),
    (
        "this_month",
        re.compile(r"\b(this month|indha maasam|indha masam)\b|இந்த மாதம்|இந்த மாசம்", re.IGNORECASE),
    ),
    (
        "next_year",
        re.compile(r"\b(next year|adutha varusham|adutha aandu)\b|அடுத்த வருடம்|அடுத்த வருஷம்|அடுத்த ஆண்டு", re.IGNORECASE),
    ),
    (
        "last_year",
        re.compile(r"\b(last year|pona varusham|pona aandu)\b|கடந்த வருடம்|போன வருஷம்|கடந்த ஆண்டு", re.IGNORECASE),
    ),
)

_UNCERTAIN_TIME_RE = re.compile(
    r"\b(sometime|some day|one day|later|soon|eventually|maybe later|konjam naal)\b|சீக்கிரம்|பிறகு|எப்போதோ",
    re.IGNORECASE,
)

_VISIT_RE = re.compile(
    r"\b(visiting|visit|visited|trip to|short trip|traveling to|travelling to|staying in|"
    r"staying at|for a week|for \d+ days|for the weekend|vacation|holiday|tour|"
    r"poitu varen|poi irukken|vanthirukken)\b|வந்திருக்கேன்|சுற்றுலா|பயணம்",
    re.IGNORECASE,
)

_MOVE_RE = re.compile(
    r"\b(moved to|moving to|relocated to|relocating to|shifted to|shifting to|"
    r"settled in|permanently living|live in|lives in|living in)\b|குடியேறி|மாறிட்டேன்|வசிக்கிறேன்",
    re.IGNORECASE,
)

_HISTORY_RE = re.compile(
    r"\b(used to|previously|formerly|earlier|years ago|months ago|was living|lived in|"
    r"worked at|last month|last year|munaadi|munnadi|pona maasam|pona varusham)\b|முன்பு|கடந்த|போன",
    re.IGNORECASE,
)

_FUTURE_RE = re.compile(
    r"\b(will |going to|planning to|plan to|scheduled for|booked for|appointment on|"
    r"moving to|tomorrow|tmrw|naalai|nalai|naalaikku|next week|next month|next year|"
    r"adutha vaaram|adutha maasam|adutha varusham)\b|நாளை|அடுத்த",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ResolvedTime:
    observation_at: datetime
    timezone: str
    effective_at: datetime | None
    effective_date: date | None
    effective_end_date: date | None
    certainty: Certainty
    relative_phrase: str | None
    matched_rule: str | None


@dataclass(frozen=True)
class TemporalRecord:
    fact_id: str
    text: str
    observation_at: datetime
    timezone: str
    temporal_kind: TemporalKind = "current_fact"
    certainty: Certainty = "exact"
    effective_at: datetime | None = None
    effective_date: date | None = None
    effective_end_date: date | None = None
    entity_key: str | None = None
    is_correction: bool = False
    superseded_by: str | None = None
    status: RecordStatus = "active"
    version: int = 1
    relative_phrase: str | None = None

    def __post_init__(self) -> None:
        _require_aware(self.observation_at)
        ZoneInfo(self.timezone)
        if self.effective_at is not None:
            _require_aware(self.effective_at)


def resolve_relative_time(
    text: str,
    observation_at: datetime,
    timezone: str,
) -> ResolvedTime:
    """Resolve relative date phrases anchored strictly to `observation_at` in `timezone`.

    Safe across delayed writes that execute after midnight or year rollover.
    """
    _require_aware(observation_at)
    tz = ZoneInfo(timezone)
    local_now = observation_at.astimezone(tz)
    anchor = local_now.date()

    def _at_start_of_day(d: date) -> datetime:
        return datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=tz)

    for rule, pattern in _RELATIVE_PATTERNS:
        m = pattern.search(text or "")
        if not m:
            continue
        phrase = m.group(0)
        if rule == "today":
            return ResolvedTime(local_now, timezone, local_now, anchor, anchor, "exact", phrase, rule)
        if rule == "tomorrow":
            d = anchor + timedelta(days=1)
            return ResolvedTime(local_now, timezone, _at_start_of_day(d), d, d, "exact", phrase, rule)
        if rule == "day_after_tomorrow":
            d = anchor + timedelta(days=2)
            return ResolvedTime(local_now, timezone, _at_start_of_day(d), d, d, "exact", phrase, rule)
        if rule == "yesterday":
            d = anchor - timedelta(days=1)
            return ResolvedTime(local_now, timezone, _at_start_of_day(d), d, d, "exact", phrase, rule)
        if rule == "next_week":
            start = anchor + timedelta(days=7 - anchor.weekday())
            end = start + timedelta(days=6)
            return ResolvedTime(local_now, timezone, _at_start_of_day(start), start, end, "approximate", phrase, rule)
        if rule == "this_week":
            start = anchor - timedelta(days=anchor.weekday())
            end = start + timedelta(days=6)
            return ResolvedTime(local_now, timezone, _at_start_of_day(start), start, end, "approximate", phrase, rule)
        if rule == "next_month":
            shifted = _add_months(anchor.replace(day=1), 1)
            start, end = _month_bounds(shifted.year, shifted.month)
            return ResolvedTime(local_now, timezone, _at_start_of_day(start), start, end, "approximate", phrase, rule)
        if rule == "last_month":
            shifted = _add_months(anchor.replace(day=1), -1)
            start, end = _month_bounds(shifted.year, shifted.month)
            return ResolvedTime(local_now, timezone, _at_start_of_day(start), start, end, "approximate", phrase, rule)
        if rule == "this_month":
            start, end = _month_bounds(anchor.year, anchor.month)
            return ResolvedTime(local_now, timezone, _at_start_of_day(start), start, end, "approximate", phrase, rule)
        if rule == "next_year":
            start, end = date(anchor.year + 1, 1, 1), date(anchor.year + 1, 12, 31)
            return ResolvedTime(local_now, timezone, _at_start_of_day(start), start, end, "approximate", phrase, rule)
        if rule == "last_year":
            start, end = date(anchor.year - 1, 1, 1), date(anchor.year - 1, 12, 31)
            return ResolvedTime(local_now, timezone, _at_start_of_day(start), start, end, "approximate", phrase, rule)

    m_unc = _UNCERTAIN_TIME_RE.search(text or "")
    if m_unc:
        return ResolvedTime(local_now, timezone, None, None, None, "uncertain", m_unc.group(0), "uncertain")

    return ResolvedTime(local_now, timezone, local_now, anchor, None, "exact", None, None)


def classify_temporal_kind(
    text: str,
    *,
    effective_date: date | None = None,
    anchor_date: date | None = None,
    is_explicit_visit: bool = False,
) -> TemporalKind:
    """Distinguish current facts, history, future plans, and temporary visits."""
    if is_explicit_visit or (_VISIT_RE.search(text or "") and not _MOVE_RE.search(text or "")):
        return "temporary_visit"
    if _MOVE_RE.search(text or "") and not re.search(r"\b(will move|moving to|plan to move|planning to move)\b", text or "", re.IGNORECASE):
        if _HISTORY_RE.search(text or "") and not re.search(r"\b(moved to|shifted to|relocated to)\b", text or "", re.IGNORECASE):
            return "history"
        return "current_fact"
    if _HISTORY_RE.search(text or ""):
        return "history"
    if effective_date is not None and anchor_date is not None and effective_date > anchor_date:
        return "future_plan"
    if _FUTURE_RE.search(text or ""):
        return "future_plan"
    return "current_fact"


def can_supersede(existing: TemporalRecord, incoming: TemporalRecord) -> bool:
    """Decide whether `incoming` may supersede `existing`.

    Critical invariant: a later temporary visit NEVER supersedes a move / current fact.
    """
    if existing.status == "superseded":
        return False
    if not existing.entity_key or existing.entity_key != incoming.entity_key:
        return False
    if incoming.observation_at < existing.observation_at and not incoming.is_correction:
        return False
    # Temporary visits never overwrite permanent facts, moves, or history.
    if incoming.temporal_kind == "temporary_visit" and existing.temporal_kind != "temporary_visit":
        return False
    # Historical remarks never overwrite current facts or future plans.
    if incoming.temporal_kind == "history" and existing.temporal_kind in ("current_fact", "future_plan"):
        return False
    # Future plans do not erase current facts unless explicitly marked as a correction.
    if incoming.temporal_kind == "future_plan" and existing.temporal_kind == "current_fact" and not incoming.is_correction:
        return False
    return True


def apply_temporal_update(
    existing_records: list[TemporalRecord],
    incoming: TemporalRecord,
) -> list[TemporalRecord]:
    """Return a new list with `incoming` added and eligible prior records superseded."""
    updated: list[TemporalRecord] = []
    max_version = 0
    for rec in existing_records:
        if rec.entity_key and rec.entity_key == incoming.entity_key:
            max_version = max(max_version, rec.version)
        if can_supersede(rec, incoming):
            updated.append(replace(rec, superseded_by=incoming.fact_id, status="superseded"))
        else:
            updated.append(rec)

    next_version = max(incoming.version, max_version + 1) if (incoming.entity_key and max_version > 0) else incoming.version
    updated.append(replace(incoming, version=next_version))
    return updated


def _version_sort_key(rec: TemporalRecord) -> tuple[int, float, int, str]:
    is_active = 1 if rec.status == "active" else 0
    return (is_active, rec.observation_at.timestamp(), rec.version, rec.fact_id)


def ensure_latest_versions_included(
    search_results: list[TemporalRecord],
    all_records: list[TemporalRecord],
    *,
    limit: int,
) -> list[TemporalRecord]:
    """Deterministically ensure the latest version of any changed booking/appointment reaches the prompt.

    Even when earlier versions fill the top-k search results, this replaces superseded
    duplicates with the latest active version for the same `entity_key` within `limit`.
    """
    if limit <= 0:
        return []

    latest_by_entity: dict[str, TemporalRecord] = {}
    for rec in all_records:
        if not rec.entity_key:
            continue
        prev = latest_by_entity.get(rec.entity_key)
        if prev is None or _version_sort_key(rec) > _version_sort_key(prev):
            latest_by_entity[rec.entity_key] = rec

    selected: list[TemporalRecord] = []
    seen_ids: set[str] = set()
    seen_entities: set[str] = set()

    for rec in search_results:
        if len(selected) >= limit:
            break
        key = rec.entity_key
        if key and key in latest_by_entity:
            latest = latest_by_entity[key]
            # Upgrade superseded hit to its latest version, keeping one canonical slot per entity.
            if key in seen_entities:
                continue
            if latest.fact_id not in seen_ids:
                selected.append(latest)
                seen_ids.add(latest.fact_id)
                seen_entities.add(key)
        else:
            if rec.fact_id not in seen_ids:
                selected.append(rec)
                seen_ids.add(rec.fact_id)
                if key:
                    seen_entities.add(key)

    return selected
