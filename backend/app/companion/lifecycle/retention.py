"""Per-agent separate retention policy evaluator for memories vs chats.

Enforces Decision 12:
- Separate retention windows for memories and chats within admin maximums.
- Pure timestamp evaluation: never forces an added classification onto Mem0.
- Active even when `memory_enabled=False`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from app.companion.agent_config import ClientPolicy, ConfigError, EffectiveConfig

RetentionKind = Literal["memory", "chat"]


def _ensure_aware(dt: datetime) -> datetime:
    if dt.utcoffset() is None:
        raise ValueError("Timezone-aware datetime is required")
    return dt.astimezone(timezone.utc)


@dataclass(frozen=True)
class RetentionRecord:
    record_id: str
    kind: RetentionKind
    created_at: datetime

    def __post_init__(self) -> None:
        if self.kind not in ("memory", "chat"):
            raise ValueError(f"Invalid retention record kind: {self.kind!r}")
        _ensure_aware(self.created_at)


@dataclass(frozen=True)
class EffectiveRetention:
    tenant_id: str
    agent_id: str
    memory_days: int | None
    chat_days: int | None
    active: bool = True  # Always active even when memory_enabled=False
    classifier_model_calls: int = 0


@dataclass(frozen=True)
class RetentionResult:
    expired_memory_ids: tuple[str, ...]
    expired_chat_ids: tuple[str, ...]
    memory_cutoff: datetime | None
    chat_cutoff: datetime | None
    active: bool = True
    classifier_model_calls: int = 0


def _resolve_axis(agent_days: int | None, admin_max: int | None, label: str) -> int | None:
    if agent_days is not None:
        if isinstance(agent_days, bool) or agent_days <= 0:
            raise ConfigError(f"{label} must be a positive integer or null")
        if admin_max is not None and agent_days > admin_max:
            raise ConfigError(f"{label} ({agent_days}) exceeds admin maximum ({admin_max})")
        return agent_days
    return admin_max


def compute_effective_retention(
    config: EffectiveConfig,
    policy: ClientPolicy | None = None,
) -> EffectiveRetention:
    """Compute effective memory vs chat retention days within admin maximums."""
    admin_mem = policy.max_retention_memory_days if policy else None
    admin_chat = policy.max_retention_chat_days if policy else None
    return EffectiveRetention(
        tenant_id=config.tenant_id,
        agent_id=config.agent_id,
        memory_days=_resolve_axis(config.retention_memory_days, admin_mem, "retention_memory_days"),
        chat_days=_resolve_axis(config.retention_chat_days, admin_chat, "retention_chat_days"),
        active=True,
        classifier_model_calls=0,
    )


def evaluate_expired_ids(
    records: list[RetentionRecord],
    *,
    now: datetime,
    retention: EffectiveRetention | None = None,
    memory_days: int | None = None,
    chat_days: int | None = None,
) -> RetentionResult:
    """Compute expired memory and chat record IDs independently with zero model calls."""
    now_utc = _ensure_aware(now)
    eff_mem = retention.memory_days if retention is not None else memory_days
    eff_chat = retention.chat_days if retention is not None else chat_days

    mem_cutoff = now_utc - timedelta(days=eff_mem) if eff_mem is not None else None
    chat_cutoff = now_utc - timedelta(days=eff_chat) if eff_chat is not None else None

    expired_mem: list[str] = []
    expired_chat: list[str] = []
    for rec in records:
        created_utc = _ensure_aware(rec.created_at)
        if rec.kind == "memory" and mem_cutoff is not None and created_utc <= mem_cutoff:
            expired_mem.append(rec.record_id)
        elif rec.kind == "chat" and chat_cutoff is not None and created_utc <= chat_cutoff:
            expired_chat.append(rec.record_id)

    return RetentionResult(
        expired_memory_ids=tuple(expired_mem),
        expired_chat_ids=tuple(expired_chat),
        memory_cutoff=mem_cutoff,
        chat_cutoff=chat_cutoff,
        active=True,
        classifier_model_calls=0,
    )
