"""Release B lifecycle modules: runtime routing, temporal context, sharing, forgetting, and retention."""

from .forgetting import (
    ACTION_KINDS,
    BULK_ACTIONS,
    RESURRECTION_SOURCES,
    BlockDecision,
    ClarificationResult,
    ConfirmationToken,
    DeletionMarker,
    ForgetResult,
    ForgettingService,
    ForgettingStore,
    StorageAdapter,
    detect_ambiguity,
    hash_content,
    hash_ref,
)
from .retention import (
    EffectiveRetention,
    RetentionRecord,
    RetentionResult,
    compute_effective_retention,
    evaluate_expired_ids,
)
from .runtime_router import (
    ENTRY_POINTS,
    DispatchDecision,
    EngineRouter,
    MemoryPauseTracker,
    PairBuffer,
    PendingExchange,
    SmallTalkDecision,
    emergency_memory_off_enabled,
    route_small_talk,
)
from .sharing import (
    AccessDecision,
    MemoryReference,
    SharedItem,
    SharingGrant,
    SharingStore,
)
from .time_context import (
    ResolvedTime,
    TemporalRecord,
    apply_temporal_update,
    build_reply_clock_for_message,
    can_supersede,
    classify_temporal_kind,
    ensure_latest_versions_included,
    resolve_relative_time,
)

__all__ = [
    # runtime_router
    "ENTRY_POINTS",
    "DispatchDecision",
    "EngineRouter",
    "MemoryPauseTracker",
    "PairBuffer",
    "PendingExchange",
    "SmallTalkDecision",
    "emergency_memory_off_enabled",
    "route_small_talk",
    # time_context
    "ResolvedTime",
    "TemporalRecord",
    "apply_temporal_update",
    "build_reply_clock_for_message",
    "can_supersede",
    "classify_temporal_kind",
    "ensure_latest_versions_included",
    "resolve_relative_time",
    # sharing
    "AccessDecision",
    "MemoryReference",
    "SharedItem",
    "SharingGrant",
    "SharingStore",
    # forgetting
    "ACTION_KINDS",
    "BULK_ACTIONS",
    "RESURRECTION_SOURCES",
    "BlockDecision",
    "ClarificationResult",
    "ConfirmationToken",
    "DeletionMarker",
    "ForgetResult",
    "ForgettingService",
    "ForgettingStore",
    "StorageAdapter",
    "detect_ambiguity",
    "hash_content",
    "hash_ref",
    # retention
    "EffectiveRetention",
    "RetentionRecord",
    "RetentionResult",
    "compute_effective_retention",
    "evaluate_expired_ids",
]
