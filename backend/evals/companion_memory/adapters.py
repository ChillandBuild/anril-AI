"""Pluggable memory engine adapters for the unified companion evaluation harness.

Keeps production code untouched while allowing Card, manual notes (historical replay),
improved Anril memory, and Mem0 to be benchmarked behind one identical interface.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol

_NOTE_TAKER_LOCK = asyncio.Lock()
_MODEL_LOCK = asyncio.Lock()


@asynccontextmanager
async def _override_extraction_model(model: str | None):
    """Thread `extraction_model` into `ai_reply._llm_chat` calls for the duration of an ingest step."""
    if not model:
        yield
        return
    from app.services import ai_reply

    async with _MODEL_LOCK:
        orig = ai_reply._llm_chat

        async def _wrapped(messages, *args, **kwargs):
            kwargs["model"] = model
            return await orig(messages, *args, **kwargs)

        ai_reply._llm_chat = _wrapped
        try:
            yield
        finally:
            ai_reply._llm_chat = orig


def _parse_now(today: str | datetime | None) -> datetime | None:
    if today is None:
        return None
    if isinstance(today, datetime):
        return today if today.tzinfo else today.replace(tzinfo=timezone.utc)
    try:
        dt = datetime.fromisoformat(str(today).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


@dataclass
class EvalContext:
    tenant_id: str
    companion_id: str
    end_user_id: str
    companion: dict[str, Any] = field(default_factory=dict)
    person: dict[str, Any] | None = None
    external_user_id: str | None = None


class MemoryEvalAdapter(Protocol):
    name: str
    extraction_model: str | None
    bypassed_stages: tuple[str, ...]

    async def ingest(
        self,
        db: Any,
        ctx: EvalContext,
        messages: list[dict[str, Any]],
        *,
        today: str,
        context_messages: list[dict[str, Any]] = (),
    ) -> dict[str, Any]: ...

    async def retrieve(
        self,
        db: Any,
        ctx: EvalContext,
        message: str,
        *,
        today: str,
        rewrite: Any = None,
    ) -> str: ...

    def snapshot(self, db: Any, ctx: EvalContext) -> dict[str, Any]: ...

    async def forget_fact(self, db: Any, ctx: EvalContext, fact_id: str) -> None: ...

    async def forget_user(self, db: Any, ctx: EvalContext) -> None: ...

    def explain_last_step(self) -> dict[str, Any]: ...


def _companion_with_engine(companion: dict[str, Any], engine: str) -> dict[str, Any]:
    """Always override memory_engine inside evals (fixes real.py leaving 'mem0' from exported JSON)."""
    out = dict(companion)
    out["memory_engine"] = engine
    return out


class CardAdapter:
    """Adapter for Anril Memory Card v1 (`engine='card'`)."""

    name = "card"
    is_implemented = True
    capabilities: dict[str, bool] = {"ingest": True, "retrieve": True, "forget": True, "model_override": True}
    bypassed_stages: tuple[str, ...] = ()

    def __init__(self, extraction_model: str | None = None):
        self.extraction_model = extraction_model
        self._last: dict[str, Any] = {}

    async def ingest(
        self,
        db: Any,
        ctx: EvalContext,
        messages: list[dict[str, Any]],
        *,
        today: str,
        context_messages: list[dict[str, Any]] = (),
    ) -> dict[str, Any]:
        from app.companion import memory_card, memory_refresh

        companion = _companion_with_engine(ctx.companion, "card")
        async with _override_extraction_model(self.extraction_model):
            res = await memory_refresh._refresh(companion, ctx.end_user_id)
        self._last = {
            "engine": "card",
            "outcome": res,
            "extraction_model": self.extraction_model,
            "note_taker": memory_card.__name__,
        }
        return self._last

    async def retrieve(
        self,
        db: Any,
        ctx: EvalContext,
        message: str,
        *,
        today: str,
        rewrite: Any = None,
    ) -> str:
        from app.companion.memory_card import MemoryCard

        companion = _companion_with_engine(ctx.companion, "card")
        text = await MemoryCard().context_for(
            ctx.tenant_id, ctx.companion_id, ctx.end_user_id, message,
            companion=companion, person=ctx.person, rewrite=rewrite,
        )
        self._last = {"engine": "card", "context_chars": len(text)}
        return text

    def snapshot(self, db: Any, ctx: EvalContext) -> dict[str, Any]:
        return _snapshot_simdb(db, ctx, engine="card")

    async def forget_fact(self, db: Any, ctx: EvalContext, fact_id: str) -> None:
        from app.companion import memory

        ext_id = ctx.external_user_id or ctx.end_user_id
        await memory.forget_fact(ctx.tenant_id, ctx.companion_id, ext_id, fact_id)

    async def forget_user(self, db: Any, ctx: EvalContext) -> None:
        from app.companion import store

        await store.forget_memory(ctx.tenant_id, ctx.end_user_id)

    def explain_last_step(self) -> dict[str, Any]:
        return dict(self._last)


class ManualNotesAdapter:
    """Replays hand-selected memory notes (used for historical oracle/upper-bound comparisons).

    Explicitly marks extraction, validation, storage, and retrieval as `bypassed`.
    """

    name = "manual_notes"
    is_implemented = True
    capabilities: dict[str, bool] = {"ingest": False, "retrieve": True, "forget": False, "model_override": False}
    extraction_model: str | None = None
    bypassed_stages: tuple[str, ...] = ("extraction", "validation", "storage", "retrieval")

    def __init__(self, notes_by_case: dict[str, str] | None = None):
        self.notes_by_case = dict(notes_by_case or {})
        self._last: dict[str, Any] = {}

    async def ingest(
        self,
        db: Any,
        ctx: EvalContext,
        messages: list[dict[str, Any]],
        *,
        today: str,
        context_messages: list[dict[str, Any]] = (),
    ) -> dict[str, Any]:
        self._last = {"engine": self.name, "bypassed": True}
        return self._last

    async def retrieve(
        self,
        db: Any,
        ctx: EvalContext,
        message: str,
        *,
        today: str,
        rewrite: Any = None,
    ) -> str:
        note = self.notes_by_case.get(ctx.end_user_id, "")
        self._last = {"engine": self.name, "bypassed": True, "context_chars": len(note)}
        return note

    def snapshot(self, db: Any, ctx: EvalContext) -> dict[str, Any]:
        return {"facts": [], "entities": [], "clashes": [], "chunks": [], "bypassed": True}

    async def forget_fact(self, db: Any, ctx: EvalContext, fact_id: str) -> None:
        return None

    async def forget_user(self, db: Any, ctx: EvalContext) -> None:
        self.notes_by_case.pop(ctx.end_user_id, None)

    def explain_last_step(self) -> dict[str, Any]:
        return dict(self._last)


class ExternalEngineAdapter:
    """Contract stub (incomplete) for benchmarking future engines (improved Anril, Mem0) in Phase 4."""

    is_implemented = False
    capabilities: dict[str, bool] = {"ingest": False, "retrieve": False, "forget": False, "model_override": False}
    bypassed_stages: tuple[str, ...] = ()

    def __init__(self, name: str, extraction_model: str | None = None):
        self.name = name
        self.extraction_model = extraction_model
        self._last: dict[str, Any] = {}

    def _not_wired(self) -> None:
        raise NotImplementedError(
            f"Memory adapter {self.name!r} is not implemented in Phase 1. "
            "Implement MemoryEvalAdapter (ingest, retrieve, snapshot, forget_fact, forget_user) in adapters.py."
        )

    async def ingest(self, db, ctx, messages, *, today, context_messages=()):
        self._not_wired()

    async def retrieve(self, db, ctx, message, *, today, rewrite=None):
        self._not_wired()

    def snapshot(self, db, ctx):
        self._not_wired()

    async def forget_fact(self, db, ctx, fact_id):
        self._not_wired()

    async def forget_user(self, db, ctx):
        self._not_wired()

    def explain_last_step(self) -> dict[str, Any]:
        return dict(self._last)


def _snapshot_simdb(db: Any, ctx: EvalContext, *, engine: str | None = None) -> dict[str, Any]:
    """Read memory rows from in-memory SimDB for one (tenant, companion, end_user) scope."""
    tables = getattr(db, "tables", {}) or {}

    def _scoped(table_name: str, *, filter_engine: bool = False) -> list[dict[str, Any]]:
        rows = tables.get(table_name, [])
        out = []
        for row in rows:
            if row.get("tenant_id") != ctx.tenant_id:
                continue
            if row.get("end_user_id") != ctx.end_user_id:
                continue
            if row.get("companion_id") not in (None, ctx.companion_id):
                continue
            if filter_engine and engine and row.get("engine") != engine:
                continue
            out.append(dict(row))
        return out

    return {
        "facts": _scoped("companion_memory_facts", filter_engine=True),
        "entities": _scoped("companion_memory_entities"),
        "clashes": _scoped("companion_memory_clashes"),
        "audits": _scoped("companion_memory_audits"),
        "chunks": _scoped("companion_memory_chunks"),
    }


def get_adapter(name: str, **kwargs: Any) -> MemoryEvalAdapter:
    """Resolve an adapter by engine name."""
    norm = (name or "card").strip().lower()
    if norm == "card":
        return CardAdapter(extraction_model=kwargs.get("extraction_model"))
    if norm in ("manual", "manual_notes"):
        return ManualNotesAdapter(notes_by_case=kwargs.get("notes_by_case"))
    if norm in ("mem0", "anril_v3"):
        return ExternalEngineAdapter(name=norm, extraction_model=kwargs.get("extraction_model"))
    raise ValueError(f"Unknown memory adapter {name!r}. Expected: card, manual_notes, mem0, anril_v3.")
