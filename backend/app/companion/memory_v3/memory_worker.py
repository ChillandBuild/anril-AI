"""Async background memory worker for Anril Agents (memory_v3).

Guarantees:
- Oldest unread messages processed first, default `batch_size=40`, stable ordering by
  `(created_at, seq, message_id)` for equal timestamps.
- Cursor advances ONLY after `apply_writer_ops` succeeds — never on writer failure or
  partial batch errors.
- Tombstone fencing: captures `tombstone_token` at job start and re-checks before commit
  so a stale worker CANNOT resurrect a fact deleted mid-flight.
- Concurrent job locking & idempotency backed by `LocalMemoryStore` (prevents duplicate
  writes across both concurrent tasks and separate worker instances).
- Restart recovery directly from persisted cursor.
- Retry accounting with simulated exponential backoff (zero sleep, zero network).
- Optional consolidation hook fenced by the same `tombstone_token`.
"""
from __future__ import annotations

import hashlib
import inspect
from dataclasses import dataclass
from datetime import datetime
from typing import Awaitable, Callable, Protocol

from app.companion.memory_v3.contracts import (
    Scope,
    StageStatus,
    TraceCollector,
    WriterAdapter,
    WriterOp,
    WriterTask,
    utcnow,
)
from app.companion.memory_v3.memory_store import (
    CursorKey,
    InboxMessage,
    LocalMemoryStore,
    StaleTombstoneError,
    ensure_utc,
    require_scope,
)


class ConsolidationHook(Protocol):
    async def consolidate(
        self,
        scope: Scope,
        store: LocalMemoryStore,
        *,
        now: datetime,
    ) -> list[WriterOp] | tuple[WriterOp, ...]: ...


@dataclass(frozen=True)
class WorkerBatchResult:
    job_id: str
    scope: Scope
    status: str  # "completed" | "skipped_empty" | "skipped_duplicate" | "failed" | "fenced_stale_tombstone"
    processed_count: int
    applied_records: int
    cursor_before: CursorKey | None
    cursor_after: CursorKey | None
    tombstone_token_start: int
    tombstone_token_end: int
    retries: int = 0
    backoff_seconds: float = 0.0
    error: str | None = None


def _batch_signature(batch: list[InboxMessage], tombstone_token: int) -> str:
    raw = "|".join(
        f"{m.created_at.isoformat()}:{m.seq}:{m.message_id}" for m in batch
    ) + f"|tok={tombstone_token}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _default_batch_job_id(scope: Scope, batch: list[InboxMessage]) -> str:
    return f"batch:{scope.cache_prefix()}:{batch[0].seq}-{batch[-1].seq}"


class MemoryWorker:
    """Offline-safe async background worker draining `LocalMemoryStore` inbox batches."""

    def __init__(
        self,
        store: LocalMemoryStore,
        writer: WriterAdapter,
        *,
        batch_size: int = 40,
        max_retries: int = 3,
        base_backoff_seconds: float = 2.0,
        consolidation_hook: ConsolidationHook | None = None,
        default_task: WriterTask = WriterTask.EXTRACTION,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be >= 1")
        self.store = store
        self.writer = writer
        self.batch_size = batch_size
        self.max_retries = max(0, max_retries)
        self.base_backoff_seconds = max(0.0, base_backoff_seconds)
        self.consolidation_hook = consolidation_hook
        self.default_task = default_task

    def _compute_backoff(self, retries: int) -> float:
        if retries <= 0:
            return 0.0
        return self.base_backoff_seconds * (2 ** (retries - 1))

    async def run_once(
        self,
        scope: Scope,
        *,
        job_id: str | None = None,
        now: datetime | None = None,
        trace: TraceCollector | None = None,
        batch_size: int | None = None,
        auto_retry: bool = False,
        pre_commit_hook: Callable[[], Awaitable[None] | None] | None = None,
    ) -> WorkerBatchResult:
        """Process one oldest-first unread batch with atomic cursor & tombstone fencing."""
        require_scope(scope)
        ts = ensure_utc(now or utcnow())
        size = batch_size or self.batch_size

        token_start = self.store.get_tombstone_token(scope)
        cursor_before = self.store.get_cursor(scope)
        if job_id is not None:
            existing_job = self.store.get_job(scope, job_id)
            if existing_job is not None and existing_job.status in ("running", "completed"):
                res = WorkerBatchResult(
                    job_id=job_id,
                    scope=scope,
                    status="skipped_duplicate",
                    processed_count=0,
                    applied_records=0,
                    cursor_before=cursor_before,
                    cursor_after=cursor_before,
                    tombstone_token_start=token_start,
                    tombstone_token_end=self.store.get_tombstone_token(scope),
                )
                if trace is not None:
                    trace.record(
                        "memory_worker_batch",
                        StageStatus.SKIPPED,
                        scope=scope,
                        job_id=job_id,
                        reason_code="duplicate_or_locked",
                    )
                return res

        batch = self.store.read_unread_batch(scope, batch_size=size)

        if not batch:
            res = WorkerBatchResult(
                job_id=job_id or f"empty:{scope.cache_prefix()}",
                scope=scope,
                status="skipped_empty",
                processed_count=0,
                applied_records=0,
                cursor_before=cursor_before,
                cursor_after=cursor_before,
                tombstone_token_start=token_start,
                tombstone_token_end=self.store.get_tombstone_token(scope),
            )
            if trace is not None:
                trace.record(
                    "memory_worker_batch",
                    StageStatus.SKIPPED,
                    scope=scope,
                    job_id=res.job_id,
                    reason_code="no_unread_messages",
                )
            return res

        sig = _batch_signature(batch, token_start)
        effective_job_id = job_id or _default_batch_job_id(scope, batch)

        claimed = self.store.try_claim_job(
            scope,
            effective_job_id,
            task=self.default_task.value,
            batch_signature=sig,
            tombstone_token=token_start,
            now=ts,
        )
        if claimed is None:
            res = WorkerBatchResult(
                job_id=effective_job_id,
                scope=scope,
                status="skipped_duplicate",
                processed_count=0,
                applied_records=0,
                cursor_before=cursor_before,
                cursor_after=self.store.get_cursor(scope),
                tombstone_token_start=token_start,
                tombstone_token_end=self.store.get_tombstone_token(scope),
            )
            if trace is not None:
                trace.record(
                    "memory_worker_batch",
                    StageStatus.SKIPPED,
                    scope=scope,
                    job_id=effective_job_id,
                    reason_code="duplicate_or_locked",
                )
            return res

        retries = claimed.retries
        max_attempts = (1 + self.max_retries) if auto_retry else 1
        last_error: str | None = None
        msg_dicts = [m.to_writer_dict() for m in batch]
        existing = self.store.list_records(
            scope,
            now=ts,
            include_deleted=False,
            include_expired=False,
            include_superseded=False,
            include_tentative=True,
        )

        for _attempt in range(max_attempts):
            try:
                writer_result = await self.writer.run(
                    scope,
                    self.default_task,
                    msg_dicts,
                    existing_records=existing,
                    now=ts,
                )
                if writer_result.raw_error:
                    raise RuntimeError(writer_result.raw_error)

                # Optional test/hook point to simulate mid-flight forget() or cancellation
                if pre_commit_hook is not None:
                    hook_res = pre_commit_hook()
                    if inspect.isawaitable(hook_res):
                        await hook_res

                # Tombstone fencing check BEFORE commit
                current_token = self.store.get_tombstone_token(scope)
                current_job = self.store.get_job(scope, effective_job_id)
                if current_token != token_start or (current_job and current_job.status == "cancelled"):
                    self.store.finish_job(
                        scope,
                        effective_job_id,
                        status="cancelled",
                        error="fenced_stale_tombstone",
                        retries=retries,
                        now=ts,
                    )
                    res = WorkerBatchResult(
                        job_id=effective_job_id,
                        scope=scope,
                        status="fenced_stale_tombstone",
                        processed_count=len(batch),
                        applied_records=0,
                        cursor_before=cursor_before,
                        cursor_after=self.store.get_cursor(scope),
                        tombstone_token_start=token_start,
                        tombstone_token_end=current_token,
                        retries=retries,
                        error="stale_tombstone_token",
                    )
                    if trace is not None:
                        trace.record(
                            "memory_worker_batch",
                            StageStatus.BLOCKED,
                            scope=scope,
                            job_id=effective_job_id,
                            reason_code="stale_tombstone_token",
                        )
                    return res

                applied = self.store.apply_writer_ops(
                    scope,
                    writer_result.ops,
                    now=ts,
                    expected_tombstone_token=token_start,
                )
                # Advance cursor ONLY after apply_writer_ops succeeds
                cursor_after = self.store.advance_cursor(
                    scope,
                    batch[-1],
                    expected_tombstone_token=token_start,
                )
                self.store.finish_job(
                    scope,
                    effective_job_id,
                    status="completed",
                    retries=retries,
                    backoff_seconds=0.0,
                    now=ts,
                )
                res = WorkerBatchResult(
                    job_id=effective_job_id,
                    scope=scope,
                    status="completed",
                    processed_count=len(batch),
                    applied_records=len(applied),
                    cursor_before=cursor_before,
                    cursor_after=cursor_after,
                    tombstone_token_start=token_start,
                    tombstone_token_end=self.store.get_tombstone_token(scope),
                    retries=retries,
                )
                if trace is not None:
                    trace.record(
                        "memory_worker_batch",
                        StageStatus.OK,
                        scope=scope,
                        job_id=effective_job_id,
                        retries=retries,
                        input_tokens=writer_result.input_tokens,
                        output_tokens=writer_result.output_tokens,
                        embedding_tokens=writer_result.embedding_tokens,
                        cost_inr=writer_result.estimated_inr,
                        cost_source=writer_result.cost_source,
                        details={
                            "processed_count": len(batch),
                            "applied_records": len(applied),
                        },
                    )
                return res

            except StaleTombstoneError as exc:
                current_token = self.store.get_tombstone_token(scope)
                self.store.finish_job(
                    scope,
                    effective_job_id,
                    status="cancelled",
                    error=str(exc),
                    retries=retries,
                    now=ts,
                )
                return WorkerBatchResult(
                    job_id=effective_job_id,
                    scope=scope,
                    status="fenced_stale_tombstone",
                    processed_count=len(batch),
                    applied_records=0,
                    cursor_before=cursor_before,
                    cursor_after=self.store.get_cursor(scope),
                    tombstone_token_start=token_start,
                    tombstone_token_end=current_token,
                    retries=retries,
                    error=str(exc),
                )

            except Exception as exc:
                retries += 1
                last_error = f"{type(exc).__name__}: {exc}"
                backoff = self._compute_backoff(retries)
                self.store.finish_job(
                    scope,
                    effective_job_id,
                    status="failed",
                    error=last_error,
                    retries=retries,
                    backoff_seconds=backoff,
                    now=ts,
                )
                if auto_retry and _attempt + 1 < max_attempts:
                    # Re-claim cleanly for the next simulated retry attempt (zero sleep)
                    reclaimed = self.store.try_claim_job(
                        scope,
                        effective_job_id,
                        task=self.default_task.value,
                        batch_signature=sig,
                        tombstone_token=token_start,
                        now=ts,
                    )
                    if reclaimed is None:
                        break
                    continue

        backoff = self._compute_backoff(retries)
        res = WorkerBatchResult(
            job_id=effective_job_id,
            scope=scope,
            status="failed",
            processed_count=0,
            applied_records=0,
            cursor_before=cursor_before,
            cursor_after=self.store.get_cursor(scope),
            tombstone_token_start=token_start,
            tombstone_token_end=self.store.get_tombstone_token(scope),
            retries=retries,
            backoff_seconds=backoff,
            error=last_error,
        )
        if trace is not None:
            trace.record(
                "memory_worker_batch",
                StageStatus.FAILED,
                scope=scope,
                job_id=effective_job_id,
                retries=retries,
                reason_code="writer_or_commit_error",
                details={"backoff_seconds": backoff},
            )
        return res

    async def run_backlog(
        self,
        scope: Scope,
        *,
        max_batches: int = 100,
        now: datetime | None = None,
        trace: TraceCollector | None = None,
        batch_size: int | None = None,
        auto_retry: bool = False,
    ) -> list[WorkerBatchResult]:
        """Drain unread backlog oldest-first until empty, stopped on error, or `max_batches`."""
        require_scope(scope)
        results: list[WorkerBatchResult] = []
        for _ in range(max_batches):
            res = await self.run_once(
                scope,
                now=now,
                trace=trace,
                batch_size=batch_size,
                auto_retry=auto_retry,
            )
            if res.status == "skipped_empty":
                break
            results.append(res)
            if res.status != "completed":
                break
        return results

    async def run_consolidation(
        self,
        scope: Scope,
        *,
        job_id: str | None = None,
        now: datetime | None = None,
        trace: TraceCollector | None = None,
        pre_commit_hook: Callable[[], Awaitable[None] | None] | None = None,
    ) -> WorkerBatchResult:
        """Run optional consolidation hook fenced by `tombstone_token`."""
        require_scope(scope)
        ts = ensure_utc(now or utcnow())
        token_start = self.store.get_tombstone_token(scope)
        cursor_now = self.store.get_cursor(scope)
        effective_job_id = job_id or f"consolidate:{scope.cache_prefix()}:{token_start}"

        if self.consolidation_hook is None:
            return WorkerBatchResult(
                job_id=effective_job_id,
                scope=scope,
                status="skipped_empty",
                processed_count=0,
                applied_records=0,
                cursor_before=cursor_now,
                cursor_after=cursor_now,
                tombstone_token_start=token_start,
                tombstone_token_end=token_start,
            )

        claimed = self.store.try_claim_job(
            scope,
            effective_job_id,
            task=WriterTask.CONSOLIDATION.value,
            batch_signature=None,
            tombstone_token=token_start,
            now=ts,
        )
        if claimed is None:
            return WorkerBatchResult(
                job_id=effective_job_id,
                scope=scope,
                status="skipped_duplicate",
                processed_count=0,
                applied_records=0,
                cursor_before=cursor_now,
                cursor_after=cursor_now,
                tombstone_token_start=token_start,
                tombstone_token_end=self.store.get_tombstone_token(scope),
            )

        try:
            ops = await self.consolidation_hook.consolidate(scope, self.store, now=ts)
            if pre_commit_hook is not None:
                hook_res = pre_commit_hook()
                if inspect.isawaitable(hook_res):
                    await hook_res

            current_token = self.store.get_tombstone_token(scope)
            if current_token != token_start:
                self.store.finish_job(
                    scope,
                    effective_job_id,
                    status="cancelled",
                    error="fenced_stale_tombstone",
                    now=ts,
                )
                return WorkerBatchResult(
                    job_id=effective_job_id,
                    scope=scope,
                    status="fenced_stale_tombstone",
                    processed_count=0,
                    applied_records=0,
                    cursor_before=cursor_now,
                    cursor_after=cursor_now,
                    tombstone_token_start=token_start,
                    tombstone_token_end=current_token,
                    error="stale_tombstone_token",
                )

            applied = self.store.apply_writer_ops(
                scope,
                list(ops),
                now=ts,
                expected_tombstone_token=token_start,
            )
            self.store.finish_job(scope, effective_job_id, status="completed", now=ts)
            if trace is not None:
                trace.record(
                    "memory_consolidation",
                    StageStatus.OK,
                    scope=scope,
                    job_id=effective_job_id,
                    details={"applied_records": len(applied)},
                )
            return WorkerBatchResult(
                job_id=effective_job_id,
                scope=scope,
                status="completed",
                processed_count=len(ops),
                applied_records=len(applied),
                cursor_before=cursor_now,
                cursor_after=cursor_now,
                tombstone_token_start=token_start,
                tombstone_token_end=self.store.get_tombstone_token(scope),
            )
        except StaleTombstoneError as exc:
            self.store.finish_job(scope, effective_job_id, status="cancelled", error=str(exc), now=ts)
            return WorkerBatchResult(
                job_id=effective_job_id,
                scope=scope,
                status="fenced_stale_tombstone",
                processed_count=0,
                applied_records=0,
                cursor_before=cursor_now,
                cursor_after=cursor_now,
                tombstone_token_start=token_start,
                tombstone_token_end=self.store.get_tombstone_token(scope),
                error=str(exc),
            )
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            self.store.finish_job(scope, effective_job_id, status="failed", error=err, now=ts)
            return WorkerBatchResult(
                job_id=effective_job_id,
                scope=scope,
                status="failed",
                processed_count=0,
                applied_records=0,
                cursor_before=cursor_now,
                cursor_after=cursor_now,
                tombstone_token_start=token_start,
                tombstone_token_end=self.store.get_tombstone_token(scope),
                retries=claimed.retries + 1,
                backoff_seconds=self._compute_backoff(claimed.retries + 1),
                error=err,
            )
