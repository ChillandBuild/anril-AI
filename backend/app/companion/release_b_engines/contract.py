"""The one contract between the Release B runtime and a real memory engine.

Release B owns settings, pause, budgets, timing and observability. The engine owns memory
intelligence: Mem0 keeps native extraction, reconciliation and retrieval. An engine never calls a provider itself: every paid call goes through ``ProviderCalls``, which
reserves money in the spending ledger first.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol, runtime_checkable

EngineId = Literal["mem0_oss"]
EmbedKind = Literal["document", "query"]


class ProviderCallBlocked(RuntimeError):
    """The gateway refused before sending (budget, policy, funding). Nothing was paid."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


class ProviderCallUncertain(RuntimeError):
    """A call may have been paid for but its charge could not be confirmed. Never retry automatically."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


@dataclass(frozen=True)
class Owner:
    """Whose memory this is. Every engine call is scoped to exactly one owner."""

    tenant_id: str
    agent_id: str
    user_id: str
    conversation_id: str | None = None


@dataclass(frozen=True)
class Exchange:
    """One completed exchange: the person's message and the reply that was actually sent."""

    exchange_id: str            # stable id; the idempotency root for every paid call it causes
    user_text: str
    assistant_text: str
    observed_at: datetime       # aware datetime of the person's message
    timezone_name: str          # the person's zone at that moment (dates resolve in it, not the server's)
    said_on: str                # local date, YYYY-MM-DD, in timezone_name


@dataclass(frozen=True)
class WriterSelection:
    """Which writer(s) the agent's saved settings chose. Engines must use exactly these."""

    mode: Literal["single", "specialised"]
    single_model_id: str | None = None
    specialised: dict[str, str] | None = None   # {"semantic"|"episodic"|"procedural": model_id}

    def model_for(self, role: str) -> str:
        if self.mode == "single":
            if not self.single_model_id:
                raise ValueError("single writer mode needs a model")
            return self.single_model_id
        model = (self.specialised or {}).get(role)
        if not model:
            raise ValueError(f"no specialised writer for {role!r}")
        return model


@dataclass(frozen=True)
class WriterReply:
    text: str
    model_id: str               # the model the provider says actually answered
    input_tokens: int | None
    output_tokens: int | None
    truncated: bool = False


@runtime_checkable
class ProviderCalls(Protocol):
    """Paid calls, bound to one owner. Raises ProviderCallBlocked / ProviderCallUncertain."""

    def write(self, messages: list[dict], *, model_id: str, idempotency_key: str,
              max_output_tokens: int, json_mode: bool = True, writer_role: str = "single") -> WriterReply: ...

    def embed(self, text: str, *, kind: EmbedKind, idempotency_key: str) -> list[float]: ...


@dataclass
class SaveOutcome:
    status: Literal["stored", "nothing_to_store", "blocked", "failed", "uncertain"]
    stored_ids: list[str] = field(default_factory=list)
    updated_ids: list[str] = field(default_factory=list)
    deleted_ids: list[str] = field(default_factory=list)
    ignored_ids: list[str] = field(default_factory=list)
    extraction_events: list[dict] = field(default_factory=list)  # [{"event": ADD|UPDATE|DELETE|NONE, "id": str}]
    rejected: list[dict] = field(default_factory=list)    # [{"reason": code, "count": n}] no memory text
    writers_requested: list[str] = field(default_factory=list)
    writers_ran: list[str] = field(default_factory=list)
    llm_calls: int = 0
    embed_calls: int = 0
    code: str | None = None
    native_trace: list[str] = field(default_factory=list)  # names of real engine methods that ran
    completed_exchange_ids: list[str] | None = None  # None: engine reports only a batch result
    uncertain_exchange_id: str | None = None
    stored_ids_by_exchange: dict[str, list[str]] | None = None


@dataclass(frozen=True)
class RetrievedItem:
    record_id: str
    text: str
    score: float | None = None
    created_at: str | None = None   # when it was said/learnt (ISO, with zone); None = unknown, treated as old
    categories: tuple[str, ...] = ()
    score_details: dict | None = None


@dataclass
class Retrieved:
    context_text: str
    items: list[RetrievedItem] = field(default_factory=list)
    embed_calls: int = 0
    native_trace: list[str] = field(default_factory=list)
    diagnostics: dict | None = None


@dataclass(frozen=True)
class RecordView:
    record_id: str
    text: str
    kind: str | None = None
    created_at: str | None = None
    slot: str | None = None              # the one current fact it holds (memory_v3/memory_rules.py)
    said_at: str | None = None           # when the person said it; created_at is when it was saved
    replaces: tuple[str, ...] = ()       # text keys of memories the writer said are no longer true
    loses_to: tuple[str, ...] = ()       # text keys of memories it gives way to if they were said later
    lost_words: tuple[str, ...] = ()     # nicknames the message used that its memories dropped: for a person to check
    partially_outdated_refs: tuple[str, ...] = ()  # text keys of older cards flagged partially outdated by this card
    partially_outdated: bool = False     # True when a newer card replaced part of this card without a safe split
    outdated_at: str | None = None       # said_at/created_at of the newest card flagging this one partially outdated
    invented_dates: tuple[str, ...] = () # explicit dates in text not grounded in the user's source message
    categories: tuple[str, ...] = ()     # derived or stored categories (Phase 4A)


@runtime_checkable
class MemoryEngine(Protocol):
    engine_id: EngineId

    def save_exchanges(self, owner: Owner, exchanges: list[Exchange], *, writer: WriterSelection,
                       calls: ProviderCalls) -> SaveOutcome: ...

    def retrieve(self, owner: Owner, query: str, *, calls: ProviderCalls, now: datetime,
                 limit: int = 8) -> Retrieved: ...

    def list_records(self, owner: Owner) -> list[RecordView]: ...

    def forget_one(self, owner: Owner, record_id: str) -> bool: ...

    def forget_all(self, owner: Owner, *, all_agents: bool = False) -> int: ...

    def expire_before(self, owner: Owner, cutoff: datetime) -> int: ...

    def verify_absent(self, owner: Owner, record_ids: list[str]) -> bool: ...

    def close(self) -> None: ...
