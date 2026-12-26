import { describe, expect, it } from "vitest";
import {
  DIAGNOSTIC_SOURCES,
  DIAGNOSTIC_STAGES,
  LEDGER_STATUSES,
  RELEASE_B_ATTRIBUTION_KIND,
  RELEASE_B_CONTRACT_VERSION,
  STAGE_VERDICTS,
  containsSecretLikeText,
  dedupeBillingOperations,
  describeFailureStage,
  getLedgerStatusBadge,
  getSourceBadge,
  getVerdictBadge,
  parseBlindBatchItem,
  parseDiagnosticRecord,
  summarizeDiagnostics,
  summarizeReferenceCost,
  type DiagnosticRecord,
  type DiagnosticStageName,
} from "./release-b";

function makeRecord(overrides: Partial<DiagnosticRecord> = {}): DiagnosticRecord {
  const stageVerdicts = {} as DiagnosticRecord["stage_verdicts"];
  for (const stage of DIAGNOSTIC_STAGES) {
    stageVerdicts[stage] = {
      verdict: "pass",
      native_stage: stage,
      reason_code: null,
      memory_ids: [],
    };
  }
  return {
    contract_version: RELEASE_B_CONTRACT_VERSION,
    tenant_id: "tenant-a",
    trace_id: "trace-1",
    turn_id: "trace-1-t1",
    source: "connected_api",
    engine: "mem0_oss",
    configuration_version: "unified",
    record_version: 1,
    requested_model: "deepseek/deepseek-v4.1-flash-1214",
    actual_model: "deepseek/deepseek-v4.1-flash-1214",
    route_id: "openrouter",
    funding_source: "anril_managed",
    timings_ms: { total: 420, retrieval: 30 },
    token_usage: { input: 500, output: 120, cached: 100 },
    fallback_reason: null,
    ledger_status: "settled",
    billing_operation_id: "op-1",
    operation_completed: true,
    stage_verdicts: stageVerdicts,
    native_stages: [{ stage: "native_search", verdict: "pass", latency_ms: 30, reason_code: null }],
    cost_usd_reference: 0.012,
    end_user_hash: "userhash-1",
    agent_id: "agent-1",
    conversation_id: "conv-1",
    message_id: "msg-1",
    created_at: "2026-12-23T05:00:00+00:00",
    attribution_kind: RELEASE_B_ATTRIBUTION_KIND,
    ...overrides,
  };
}

function patchStage(
  record: DiagnosticRecord,
  stage: DiagnosticStageName,
  patch: Partial<DiagnosticRecord["stage_verdicts"][DiagnosticStageName]>,
): DiagnosticRecord {
  return {
    ...record,
    stage_verdicts: {
      ...record.stage_verdicts,
      [stage]: { ...record.stage_verdicts[stage], ...patch },
    },
  };
}

describe("Release B Memory Lab contract helpers", () => {
  it("parses valid records and rejects invalid/secret/legacy payloads", () => {
    const valid = makeRecord();
    expect(parseDiagnosticRecord(valid)).toEqual(valid);

    expect(parseDiagnosticRecord({ ...valid, engine: "mem0" })).toBeNull();
    expect(parseDiagnosticRecord({ ...valid, extra_field: "nope" })).toBeNull();
    expect(parseDiagnosticRecord({ ...valid, fallback_reason: "sk-1234567890abcdef" })).toBeNull();
    expect(parseDiagnosticRecord({ ...valid, fallback_reason: "raw user chat text" })).toBeNull();
    expect(parseDiagnosticRecord({ ...valid, route_id: "vault://secret/key" })).toBeNull();
    expect(parseDiagnosticRecord({ ...valid, token_usage: { input: -1, output: 1, cached: 0 } })).toBeNull();
    expect(parseDiagnosticRecord({ ...valid, created_at: "2026-02-30T00:00:00Z" })).toBeNull();
    expect(parseDiagnosticRecord({ ...valid, attribution_kind: "customer_invoice" })).toBeNull();

    expect(containsSecretLikeText("sk-proj-abcdefgh1234")).toBe(true);
    expect(containsSecretLikeText("AIzaSyFakeKey123456")).toBe(true);
    expect(containsSecretLikeText("Bearer token123")).toBe(true);
    expect(containsSecretLikeText("openrouter")).toBe(false);
  });

  it("exposes clear badges for all sources, verdicts, and ledger statuses", () => {
    expect(DIAGNOSTIC_SOURCES).toEqual(["playground", "connected_api", "saved_eval", "demo", "staging_replay"]);
    expect(STAGE_VERDICTS).toEqual(["pass", "fail", "not_recorded", "not_evaluated", "inconclusive"]);
    expect(LEDGER_STATUSES).toEqual([
      "settled",
      "reserved",
      "unresolved",
      "released_unbilled",
      "blocked",
      "not_recorded",
    ]);

    expect(getSourceBadge("demo").isSynthetic).toBe(true);
    expect(getSourceBadge("connected_api").isLiveTraffic).toBe(true);
    expect(getVerdictBadge("fail").tone).toBe("danger");
    expect(getVerdictBadge("not_evaluated").shortLabel).toBe("N/E");
    expect(getLedgerStatusBadge("released_unbilled").countsTowardReferenceTotal).toBe(false);
    expect(getLedgerStatusBadge("blocked").countsTowardReferenceTotal).toBe(false);
    expect(getLedgerStatusBadge("settled").countsTowardReferenceTotal).toBe(true);
  });

  it("parses strict blind items and rejects any leaked engine/model/trace field", () => {
    const blindStages = Object.fromEntries(
      DIAGNOSTIC_STAGES.map((s) => [s, { verdict: "pass", reason_code: null }]),
    );
    const blindItem = {
      contract_version: RELEASE_B_CONTRACT_VERSION,
      tenant_id: "tenant-a",
      batch_id: "batch-1",
      blind_id: "bld_0123456789abcdef01234567",
      source: "saved_eval",
      record_version: 1,
      record_digest: "a".repeat(64),
      stage_verdicts: blindStages,
      created_at: "2026-12-23T05:00:00+00:00",
    };
    expect(parseBlindBatchItem(blindItem)).toEqual(blindItem);
    expect(parseBlindBatchItem({ ...blindItem, engine: "mem0_oss" })).toBeNull();
    expect(parseBlindBatchItem({ ...blindItem, requested_model: "openai/gpt-6-luna" })).toBeNull();
    expect(parseBlindBatchItem({ ...blindItem, trace_id: "trace-1" })).toBeNull();
    expect(parseBlindBatchItem({ ...blindItem, blind_id: "mem0_oss-1" })).toBeNull();
  });

  it("pinpoints all 6 Phase 6 failure patterns without blaming completed ops", () => {
    // 0. Completed op with not_evaluated final_answer never claims pass
    const unevaluated = patchStage(makeRecord(), "final_answer", { verdict: "not_evaluated" });
    const unevalSummary = summarizeDiagnostics(unevaluated);
    expect(unevalSummary.answer_verdict).toBe("not_evaluated");
    expect(unevalSummary.explanation.toLowerCase()).toContain("never implies answer correctness");

    // 1. Successful op with incorrect answer
    const wrongAnswer = patchStage(
      makeRecord({
        engine: "ninai",
        requested_model: "deepseek/deepseek-v4.1-flash-1214",
        actual_model: "google/gemini-3.8-flash",
      }),
      "final_answer",
      { verdict: "fail", native_stage: "final_reply", reason_code: "wrong_answer" },
    );
    const s1 = summarizeDiagnostics(wrongAnswer);
    expect(s1.completed_op_with_wrong_answer).toBe(true);
    expect(s1.model_substituted).toBe(true);
    expect(s1.earliest_failing_stage).toBe("final_answer");
    expect(s1.failure_pattern).toBe("wrong_answer_after_completed_op");
    expect(describeFailureStage(s1)).toContain("final_reply");

    // 2. Missing memory
    const missing = patchStage(
      patchStage(makeRecord(), "extraction", {
        verdict: "fail",
        native_stage: "native_extraction",
        reason_code: "missing_memory",
      }),
      "final_answer",
      { verdict: "fail" },
    );
    const s2 = summarizeDiagnostics(missing);
    expect(s2.earliest_failing_stage).toBe("extraction");
    expect(s2.downstream_failing_stages).toEqual(["final_answer"]);
    expect(s2.failure_pattern).toBe("missing_memory");

    // 3. Rejected proposal
    const rejected = patchStage(makeRecord({ engine: "ninai" }), "validation", {
      verdict: "fail",
      native_stage: "evidence_validation",
      reason_code: "rejected_proposal",
    });
    const s3 = summarizeDiagnostics(rejected);
    expect(s3.earliest_failing_stage).toBe("validation");
    expect(s3.failure_pattern).toBe("rejected_proposal");

    // 4. Stale retrieval
    const stale = patchStage(makeRecord(), "retrieval", {
      verdict: "fail",
      native_stage: "native_search",
      reason_code: "stale_retrieval",
    });
    const s4 = summarizeDiagnostics(stale);
    expect(s4.earliest_failing_stage).toBe("retrieval");
    expect(s4.failure_pattern).toBe("stale_retrieval");

    // 6. Unavailable provider
    const unavailable = patchStage(
      makeRecord({
        operation_completed: false,
        ledger_status: "blocked",
        fallback_reason: "provider_unavailable",
      }),
      "extraction",
      { verdict: "fail", native_stage: "native_extraction", reason_code: "provider_unavailable" },
    );
    const s6 = summarizeDiagnostics(unavailable);
    expect(s6.failure_pattern).toBe("provider_unavailable");
    expect(s6.operation_completed).toBe(false);
  });

  it("marks confidence as suspected when earlier stages were not recorded", () => {
    const rec = patchStage(
      patchStage(makeRecord(), "write_eligibility", { verdict: "not_recorded" }),
      "retrieval",
      { verdict: "fail", reason_code: "retrieval_empty" },
    );
    const summary = summarizeDiagnostics(rec);
    expect(summary.confidence).toBe("suspected");
    expect(summary.unseen_before_stages).toEqual(["write_eligibility"]);
  });

  it("deduplicates replayed/batched charges by billing_operation_id and separates sources", () => {
    const r1 = makeRecord({
      trace_id: "t1",
      billing_operation_id: "op-shared",
      ledger_status: "reserved",
      cost_usd_reference: 0.015,
      created_at: "2026-12-23T01:00:00+00:00",
    });
    const r2 = makeRecord({
      trace_id: "t1",
      billing_operation_id: "op-shared",
      ledger_status: "settled",
      cost_usd_reference: 0.015,
      created_at: "2026-12-23T01:00:05+00:00",
    });
    const r3 = makeRecord({
      trace_id: "t2",
      billing_operation_id: "op-shared",
      ledger_status: "settled",
      cost_usd_reference: 0.015,
      created_at: "2026-12-23T01:00:06+00:00",
    });
    const released = makeRecord({
      trace_id: "t3",
      billing_operation_id: "op-rel",
      ledger_status: "released_unbilled",
      cost_usd_reference: 0.99,
    });
    const conflictA = makeRecord({
      trace_id: "t4",
      billing_operation_id: "op-conflict",
      ledger_status: "reserved",
      cost_usd_reference: 0.01,
    });
    const conflictB = makeRecord({
      trace_id: "t4",
      billing_operation_id: "op-conflict",
      ledger_status: "settled",
      cost_usd_reference: 0.02,
    });
    const demo = makeRecord({
      trace_id: "t-demo",
      source: "demo",
      billing_operation_id: "op-demo",
      ledger_status: "settled",
      cost_usd_reference: 5.0,
    });
    const unattr1 = makeRecord({
      trace_id: "tu1",
      source: "playground",
      billing_operation_id: null,
      ledger_status: "not_recorded",
      cost_usd_reference: 0.001,
    });
    const unattr2 = makeRecord({
      trace_id: "tu2",
      source: "playground",
      billing_operation_id: null,
      ledger_status: "not_recorded",
      cost_usd_reference: 0.002,
    });

    const dedup = dedupeBillingOperations([r1, r2, r3, released, conflictA, conflictB, demo, unattr1, unattr2]);
    expect(dedup.replayedDuplicatesRemoved).toBe(3);
    expect(dedup.conflictOperationIds).toEqual(["op-conflict"]);

    const summary = summarizeReferenceCost([r1, r2, r3, released, conflictA, conflictB, demo, unattr1, unattr2]);
    expect(summary.attribution_kind).toBe("internal_reference_only");
    expect(summary.customer_invoice).toBe(false);
    expect(summary.unattributed_count).toBe(2);
    expect(summary.by_source.connected_api?.total_reference_cost_usd).toBeCloseTo(0.035, 10);
    expect(summary.by_source.connected_api?.by_ledger_status.settled).toBe(2);
    expect(summary.by_source.connected_api?.by_ledger_status.released_unbilled).toBe(1);
    expect(summary.by_source.demo?.total_reference_cost_usd).toBeCloseTo(5.0, 10);
    expect(summary.by_source.playground?.total_reference_cost_usd).toBeCloseTo(0.003, 10);
  });
});
