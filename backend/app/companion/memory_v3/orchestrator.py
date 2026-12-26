"""Lead integration orchestrator for Anril Agents memory_v3 (default-off, offline-safe).

Connects Replies (A), Memory (B), Adapters (C), Clients (D), and Operations (E) through
a single scoped request pipeline with complete stage tracing, delivery-gated
clarifications, async background saves, isolated shadow mode, and immediate rollback.

All live production integrations remain disabled by default behind `RolloutConfig()`.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Awaitable, Callable

from app.companion.memory_v3.adapters import AdapterRegistry
from app.companion.memory_v3.clients import (
    ClientConfig,
    ClientContext,
    build_context_for_client,
)
from app.companion.memory_v3.contracts import (
    BudgetLimitError,
    CostSource,
    MemoryStatus,
    ReplyDecision,
    ReplyOutcome,
    Scope,
    StageStatus,
    TraceCollector,
    WriterTask,
    utcnow,
)
from app.companion.memory_v3.memory_search import HybridMemorySearch
from app.companion.memory_v3.memory_store import LocalMemoryStore
from app.companion.memory_v3.memory_worker import MemoryWorker, WorkerBatchResult
from app.companion.memory_v3.ops import (
    CallKind,
    CostTracker,
    MetricsCollector,
    RolloutController,
    ShadowRunner,
    ShadowRunResult,
)
from app.companion.memory_v3.reply_policy import (
    needs_safety_followup,
    run_reply_with_recovery,
)
from app.companion.memory_v3.writers import WriterRouter


@dataclass(frozen=True)
class OrchestratedTurnResult:
    request_id: str
    engine_selected: str
    context: ClientContext
    outcome: ReplyOutcome
    trace: TraceCollector
    queued_message_id: str | None
    shadow_result: ShadowRunResult | None = None


class _RouterWriterAdapter:
    """Thin WriterAdapter shim binding `WriterRouter` into `MemoryWorker`."""

    def __init__(self, router: WriterRouter, task: WriterTask = WriterTask.EXTRACTION) -> None:
        self._router = router
        self._task = task
        self.writer_name = "writer_router"
        self.model_id = "routed"

    async def run(self, scope: Scope, task: WriterTask, messages: list[dict[str, Any]], *, existing_records=None, now=None):
        return await self._router.run(
            scope,
            task or self._task,
            messages,
            existing_records=existing_records,
            now=now,
        )


class MemoryV3Orchestrator:
    """Unified offline-testable orchestrator wiring A+B+C+D+E behind default-off flags."""

    def __init__(
        self,
        *,
        store: LocalMemoryStore,
        search: HybridMemorySearch,
        writer_router: WriterRouter,
        rollout: RolloutController | None = None,
        metrics: MetricsCollector | None = None,
        cost_tracker: CostTracker | None = None,
        adapter_registry: AdapterRegistry | None = None,
        shadow_runner: ShadowRunner | None = None,
        idempotency_store: dict[str, ReplyDecision] | None = None,
    ) -> None:
        self.store = store
        self.search = search
        self.writer_router = writer_router
        self.rollout = rollout or RolloutController()
        self.metrics = metrics or MetricsCollector()
        self.cost_tracker = cost_tracker or CostTracker()
        self.adapter_registry = adapter_registry or AdapterRegistry()
        self.shadow_runner = shadow_runner
        self.idempotency_store = idempotency_store if idempotency_store is not None else {}
        self.worker = MemoryWorker(self.store, writer=_RouterWriterAdapter(self.writer_router), batch_size=40)

    async def process_turn(
        self,
        *,
        config: ClientConfig,
        scope: Scope,
        message: str,
        reply_provider: Callable[[int, str, list[dict[str, str]]], Awaitable[Any]],
        now: datetime | None = None,
        request_id: str | None = None,
        idempotency_key: str | None = None,
        app_data: dict[str, Any] | None = None,
        explicit_language_preference: str | None = None,
        recent_unsaved: list[dict[str, Any]] | None = None,
        unresolved_safety_active: bool = False,
        safety_resolved: bool = False,
        unknown_product_terms: tuple[str, ...] = (),
        evidence_items: tuple[str, ...] = (),
        no_closing_questions: bool = False,
        listening_only: bool = False,
        allow_optional_invitation: bool = False,
        max_tokens: int | None = 700,
        deliver_fn: Callable[[ReplyDecision], bool] | None = None,
        queue_for_memory: bool = True,
        expected_evidence_ids: tuple[str, ...] = (),
        clarification_record_id: str | None = None,
        conversation_id: str | None = None,
    ) -> OrchestratedTurnResult:
        """Execute one scoped message -> context -> reply -> screen -> delivery -> queued save turn."""
        ts = now or utcnow()
        req_id = request_id or f"req-{uuid.uuid4().hex[:12]}"
        idem_key = idempotency_key or f"{scope.cache_prefix()}:{req_id}"
        trace = TraceCollector(req_id, scope)

        # 1. Rollout flag decides active engine (always "card" when disabled / emergency_disabled).
        engine_selected = self.rollout.select_engine(scope)
        trace.record(
            "source_message",
            StageStatus.OK,
            details={"engine_selected": engine_selected, "message_len": len(message)},
        )

        # 2. Client context + permission + language resolution (exact shared path for all businesses).
        # Never mutate primary store during shadow mode.
        is_shadow = self.rollout.config.shadow_mode
        context = build_context_for_client(
            config,
            scope,
            self.store,
            self.search,
            message,
            app_data=app_data,
            explicit_language_preference=explicit_language_preference,
            recent_unsaved=recent_unsaved,
            safety_resolved=safety_resolved,
            persist_app_data=not is_shadow,
            now=ts,
        )
        retrieved_ids = tuple(c.record.id for c in context.retrieval.candidates)
        if expected_evidence_ids:
            missing = [eid for eid in expected_evidence_ids if eid not in retrieved_ids]
            r_status = StageStatus.OK if not missing else StageStatus.MISSING
            r_reason = None if not missing else "saved_but_unretrieved"
        else:
            r_status = StageStatus.OK if context.retrieval.had_hits else StageStatus.SKIPPED
            r_reason = context.retrieval.empty_reason
        trace.record(
            "retrieval",
            r_status,
            reason_code=r_reason,
            details={
                "had_hits": context.retrieval.had_hits,
                "retrieved_ids": list(retrieved_ids),
                "expected_ids": list(expected_evidence_ids),
                "returned_count": len(retrieved_ids),
            },
        )
        trace.record(
            "prompt_inclusion",
            StageStatus.OK,
            details={
                "language": context.language,
                "included_evidence_ids": list(retrieved_ids),
                "token_estimate": context.retrieval.token_estimate,
                "safety_context_present": bool(context.safety_records),
                "recent_unsaved_count": len(recent_unsaved or ()),
            },
        )

        # 3. Determine whether unresolved safety check carries over to this turn.
        urgent_records = self.store.get_urgent_safety_context(scope, now=ts)
        safety_active = unresolved_safety_active or any(
            r.status == MemoryStatus.ACTIVE for r in urgent_records
        )
        require_safety = needs_safety_followup(message, safety_active, resolved=safety_resolved)

        # 4. Bounded reply generation + validation + script repair + safe fallback.
        prompt_msgs = [
            {"role": "system", "content": context.assembled_prompt or f"Agent: {config.agent_name}"},
            {"role": "user", "content": message},
        ]

        async def _provider_adapter(attempt_no: int):
            return await reply_provider(attempt_no, context.language, prompt_msgs)

        def _budget_ok(_attempt_no: int) -> bool:
            try:
                self.cost_tracker.check_budget(scope.tenant_id, scope.user_id, additional_inr=0.0, now=ts)
                return True
            except BudgetLimitError:
                return False

        decision = await run_reply_with_recovery(
            _provider_adapter,
            idempotency_key=idem_key,
            idempotency_store=self.idempotency_store,
            cost_check_cb=_budget_ok,
            app_override=config.app_language_override,
            latest_user_preference=context.explicit_language_preference,
            agent_default=config.default_language,
            max_tokens=max_tokens,
            message=message,
            unresolved_safety_active=safety_active,
            safety_resolved=safety_resolved,
            safety_required=require_safety,
            evidence_items=evidence_items + ((context.assembled_prompt,) if context.assembled_prompt else ()),
            unknown_product_terms=unknown_product_terms,
            listening_only=listening_only,
            no_closing_questions=no_closing_questions,
            allow_optional_invitation=allow_optional_invitation,
        )

        total_in = sum(a.input_tokens for a in decision.attempts)
        total_out = sum(a.output_tokens for a in decision.attempts)
        total_inr = sum(a.estimated_inr for a in decision.attempts)
        trace.record(
            "draft",
            StageStatus.OK if decision.attempts else StageStatus.MISSING,
            input_tokens=total_in,
            output_tokens=total_out,
            cost_inr=total_inr,
            cost_source=CostSource.ZERO_LOCAL if total_inr == 0 else CostSource.SIMULATED_ESTIMATE,
            retries=max(0, len(decision.attempts) - 1),
            details={"attempt_count": len(decision.attempts), "first_failure": decision.first_failure},
        )
        v_status = StageStatus.BLOCKED if decision.blocked_reasons else StageStatus.OK
        trace.record(
            "validation",
            v_status,
            reason_code=decision.first_failure,
            details={
                "repaired": decision.repaired,
                "blocked_reasons": list(decision.blocked_reasons),
                "used_fallback": decision.used_fallback,
            },
        )
        trace.record(
            "final_answer",
            StageStatus.OK if decision.final_text else StageStatus.BLOCKED,
            details={"used_fallback": decision.used_fallback, "status": decision.status.value},
        )

        # 5. Delivery acknowledgement — clarification is marked asked ONLY after real delivery ack!
        delivered = bool(deliver_fn(decision)) if deliver_fn is not None else True
        delivery_error = None if delivered else "delivery_rejected_or_failed"
        outcome = ReplyOutcome(
            request_id=req_id,
            scope=scope,
            decision=decision,
            delivered=delivered,
            delivered_at=ts if delivered else None,
            delivery_error=delivery_error,
        )
        trace.record(
            "delivery",
            StageStatus.OK if delivered else StageStatus.FAILED,
            reason_code=delivery_error,
            details={"delivered": delivered},
        )
        if clarification_record_id is not None:
            self.store.mark_clarification_delivered(scope, clarification_record_id, delivered=delivered)

        # 6. Record metrics & cost (explicit user-turn & conversation denominators).
        conv_id = conversation_id or scope.conversation_id or req_id
        self.cost_tracker.record_turn(
            scope.tenant_id, scope.user_id, conversation_id=conv_id, turn_id=req_id
        )
        for idx, att in enumerate(decision.attempts):
            self.cost_tracker.record_cost(
                scope.tenant_id,
                scope.user_id,
                CallKind.RETRY if idx > 0 else CallKind.REPLY,
                att.estimated_inr,
                cost_source=CostSource.ZERO_LOCAL if att.estimated_inr == 0 else CostSource.SIMULATED_ESTIMATE,
                input_tokens=att.input_tokens,
                output_tokens=att.output_tokens,
                conversation_id=conv_id,
                turn_id=req_id,
                timestamp=ts,
            )
        self.metrics.ingest_many(trace.events)

        # 7. Enqueue ordinary user turn for async background memory saving (never blocks reply; never in shadow mode).
        queued_msg_id: str | None = None
        if queue_for_memory and not is_shadow:
            msg_rec = self.store.append_message(
                scope,
                role="user",
                content=message,
                created_at=ts,
                language=context.language,
            )
            queued_msg_id = msg_rec.message_id
            trace.record(
                "save",
                StageStatus.OK,
                details={"queued_message_id": queued_msg_id, "mode": "async_queued"},
            )

        # 8. Optional isolated shadow run (zero real sends, zero primary mutations).
        shadow_res: ShadowRunResult | None = None
        if self.shadow_runner is not None and is_shadow:
            shadow_res = self.shadow_runner.run(
                scope,
                query=message,
                now=ts,
            )

        return OrchestratedTurnResult(
            request_id=req_id,
            engine_selected=engine_selected,
            context=context,
            outcome=outcome,
            trace=trace,
            queued_message_id=queued_msg_id,
            shadow_result=shadow_res,
        )

    async def drain_memory(self, scope: Scope, *, now: datetime | None = None) -> list[WorkerBatchResult]:
        """Run the async background worker unless paused by operations/rollback."""
        if self.rollout.config.pause_workers:
            return []
        return await self.worker.run_backlog(scope, now=now or utcnow())
