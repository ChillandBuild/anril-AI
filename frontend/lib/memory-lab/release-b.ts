// Release B Memory Lab v2 contract helpers.
// Mirrors backend/app/companion/memory_lab_v2.py field names verbatim (snake_case wire shape)
// so backend diagnostic records parse directly with zero lossy translation.
//
// Invariants (Phase 6 & Decisions 06, 09, 11, 17, 18):
//  1. Metadata-only: never accept plaintext API keys or raw conversational text in failure reasons,
//     fallback reasons, route IDs, funding sources, or blind review items.
//  2. Distinct sources (playground, connected_api, saved_eval, demo, staging_replay) stay labeled
//     and separated in cost/verdict summaries.
//  3. A completed operation NEVER implies final_answer === "pass".
//  4. Cost deduplication groups by billing_operation_id so replayed/batched charges count once.
//     Internal reference attribution only — NOT customer invoices (Release C).

export const RELEASE_B_CONTRACT_VERSION = "memory-lab-2" as const;
export const RELEASE_B_ATTRIBUTION_KIND = "internal_reference_only" as const;

export const DIAGNOSTIC_SOURCES = [
  "playground",
  "connected_api",
  "saved_eval",
  "demo",
  "staging_replay",
] as const;
export type DiagnosticSource = (typeof DIAGNOSTIC_SOURCES)[number];

// Explicit exclusion: legacy ambiguous token "mem0" is always rejected.
export const DIAGNOSTIC_ENGINES = ["mem0_oss", "ninai", "card", "card_v2"] as const;
export type DiagnosticEngine = (typeof DIAGNOSTIC_ENGINES)[number];

export const DIAGNOSTIC_STAGES = [
  "write_eligibility",
  "extraction",
  "validation",
  "storage",
  "retrieval",
  "prompt_inclusion",
  "interpretation",
  "final_answer",
  "language",
] as const;
export type DiagnosticStageName = (typeof DIAGNOSTIC_STAGES)[number];

export const STAGE_VERDICTS = [
  "pass",
  "fail",
  "not_recorded",
  "not_evaluated",
  "inconclusive",
] as const;
export type StageVerdictValue = (typeof STAGE_VERDICTS)[number];

export const LEDGER_STATUSES = [
  "settled",
  "reserved",
  "unresolved",
  "released_unbilled",
  "blocked",
  "not_recorded",
] as const;
export type LedgerStatus = (typeof LEDGER_STATUSES)[number];

const V1_REASON_CODES = `
empty filler symbols_only unsafe_or_oversized deletion_request eligibility_skipped context_assembly_failed storage_failed
spend_refused writer_rate_limited writer_failed wrong_model_returned truncated_output invalid_response
no_memory_changed certainty_downgraded conflict embedding_failed chart_guard reply_failed empty_reply
native_add_unclear malformed_llm_output search_failed no_memory no_context duplicate no_proposals
reported_about_someone_else permanence_not_stated one_off_request temporary_mood hypothetical joke
trait_not_stated habit_not_event hedge_dropped not_an_object scope_in_model_output delete_needs_trusted_path
writer_deferred unsupported_type restricted_kind missing_field unknown_source not_user_statement
context_only_source quote_not_in_source unsafe_content subject_not_supported direction_reversed
sensitive_inference_requires_evidence unsupported_detail visit_is_not_a_move planned_move_is_not_a_home
negation_reversed unsupported_behaviour rule_must_be_own
reported_by_someone_else about_a_relative third_person third_person_verb
confirmation_evidence_mismatch behaviour_value_too_long privileged_auto_confirm privileged_consent_override
privileged_external_action privileged_payment_auth privileged_permission_change privileged_private_data_access
privileged_system_override privileged_tenant_policy privileged_tool_trigger other_person_preference_as_self
inference_not_stated habit_as_appointment plan_as_completed joke_as_preference mood_as_trait
past_residence_as_current weather_as_climate trivia_as_personal_fact
`.trim().split(/\s+/);

const RELEASE_B_REASON_CODES = [
  "wrong_answer",
  "missing_memory",
  "rejected_proposal",
  "stale_retrieval",
  "provider_unavailable",
  "model_mismatch",
  "wrong_language",
  "prompt_omitted_memory",
  "misinterpreted_memory",
  "eligibility_blocked",
  "extraction_empty",
  "validation_rejected",
  "conflict_stale",
  "storage_unavailable",
  "retrieval_empty",
  "retrieval_stale",
  "budget_blocked",
  "spend_blocked",
  "ledger_unresolved",
  "fallback_used",
  "route_unavailable",
  "credential_unavailable",
  "embedding_unavailable",
  "rate_limited",
  "timeout",
  "output_truncated",
  "secret_redacted",
  "blind_review_revoked",
  "late_review",
  "not_recorded",
  "inconclusive_evidence",
  "manual_override",
  "provider_error",
] as const;

export const FAILURE_REASON_CODES: ReadonlySet<string> = new Set([
  ...V1_REASON_CODES,
  ...RELEASE_B_REASON_CODES,
]);

export const DIAGNOSTIC_STAGE_LABEL: Record<DiagnosticStageName, string> = {
  write_eligibility: "Write eligibility",
  extraction: "Extraction",
  validation: "Validation",
  storage: "Storage",
  retrieval: "Retrieval",
  prompt_inclusion: "Prompt inclusion",
  interpretation: "Interpretation",
  final_answer: "Final answer",
  language: "Language",
};

export type BadgeTone = "neutral" | "success" | "danger" | "warning" | "info";

export interface SourceBadge {
  source: DiagnosticSource;
  label: string;
  tone: BadgeTone;
  description: string;
  isLiveTraffic: boolean;
  isSynthetic: boolean;
}

export const SOURCE_BADGE: Record<DiagnosticSource, SourceBadge> = {
  playground: {
    source: "playground",
    label: "Playground",
    tone: "info",
    description: "Internal test chat in the Anril playground.",
    isLiveTraffic: false,
    isSynthetic: false,
  },
  connected_api: {
    source: "connected_api",
    label: "Connected API",
    tone: "success",
    description: "Live turn received through a client's connected API.",
    isLiveTraffic: true,
    isSynthetic: false,
  },
  saved_eval: {
    source: "saved_eval",
    label: "Saved Eval",
    tone: "neutral",
    description: "Offline or saved evaluation artifact.",
    isLiveTraffic: false,
    isSynthetic: false,
  },
  demo: {
    source: "demo",
    label: "Demo",
    tone: "warning",
    description: "Synthetic demo data for previewing screens; never a real measurement.",
    isLiveTraffic: false,
    isSynthetic: true,
  },
  staging_replay: {
    source: "staging_replay",
    label: "Staging Replay",
    tone: "info",
    description: "Replayed staging traffic kept separate from live production metrics.",
    isLiveTraffic: false,
    isSynthetic: false,
  },
};

export interface VerdictBadge {
  verdict: StageVerdictValue;
  label: string;
  shortLabel: string;
  tone: BadgeTone;
}

export const VERDICT_BADGE: Record<StageVerdictValue, VerdictBadge> = {
  pass: { verdict: "pass", label: "Pass", shortLabel: "PASS", tone: "success" },
  fail: { verdict: "fail", label: "Fail", shortLabel: "FAIL", tone: "danger" },
  not_recorded: { verdict: "not_recorded", label: "Not recorded", shortLabel: "N/R", tone: "neutral" },
  not_evaluated: { verdict: "not_evaluated", label: "Not evaluated", shortLabel: "N/E", tone: "neutral" },
  inconclusive: { verdict: "inconclusive", label: "Inconclusive", shortLabel: "INC", tone: "warning" },
};

export interface LedgerStatusBadge {
  status: LedgerStatus;
  label: string;
  tone: BadgeTone;
  countsTowardReferenceTotal: boolean;
}

export const LEDGER_STATUS_BADGE: Record<LedgerStatus, LedgerStatusBadge> = {
  settled: { status: "settled", label: "Settled", tone: "success", countsTowardReferenceTotal: true },
  reserved: { status: "reserved", label: "Reserved", tone: "info", countsTowardReferenceTotal: true },
  unresolved: { status: "unresolved", label: "Unresolved", tone: "warning", countsTowardReferenceTotal: true },
  released_unbilled: {
    status: "released_unbilled",
    label: "Released (unbilled)",
    tone: "neutral",
    countsTowardReferenceTotal: false,
  },
  blocked: { status: "blocked", label: "Blocked", tone: "danger", countsTowardReferenceTotal: false },
  not_recorded: {
    status: "not_recorded",
    label: "Not recorded",
    tone: "neutral",
    countsTowardReferenceTotal: true,
  },
};

export interface TokenUsage {
  input: number | null;
  output: number | null;
  cached: number | null;
}

export interface DiagnosticStageVerdict {
  verdict: StageVerdictValue;
  native_stage: string | null;
  reason_code: string | null;
  memory_ids: string[];
}

export interface BlindStageVerdict {
  verdict: StageVerdictValue;
  reason_code: string | null;
}

export interface NativeStageEvent {
  stage: string;
  verdict: StageVerdictValue;
  latency_ms: number | null;
  reason_code: string | null;
}

export interface DiagnosticRecord {
  contract_version: typeof RELEASE_B_CONTRACT_VERSION;
  tenant_id: string;
  trace_id: string;
  turn_id: string;
  source: DiagnosticSource;
  engine: DiagnosticEngine;
  configuration_version: string | null;
  record_version: number;
  requested_model: string | null;
  actual_model: string | null;
  route_id: string;
  funding_source: string;
  timings_ms: Record<string, number | null>;
  token_usage: TokenUsage;
  fallback_reason: string | null;
  ledger_status: LedgerStatus;
  billing_operation_id: string | null;
  operation_completed: boolean;
  stage_verdicts: Record<DiagnosticStageName, DiagnosticStageVerdict>;
  native_stages: NativeStageEvent[];
  cost_usd_reference: number | null;
  end_user_hash: string | null;
  agent_id: string | null;
  conversation_id: string | null;
  message_id: string | null;
  created_at: string;
  attribution_kind: typeof RELEASE_B_ATTRIBUTION_KIND;
}

export interface BlindBatchItem {
  contract_version: typeof RELEASE_B_CONTRACT_VERSION;
  tenant_id: string;
  batch_id: string;
  blind_id: string;
  source: DiagnosticSource;
  record_version: number;
  record_digest: string;
  stage_verdicts: Record<DiagnosticStageName, BlindStageVerdict>;
  created_at: string;
}

export interface DiagnosticSummary {
  tenant_id: string;
  trace_id: string;
  turn_id: string;
  source: DiagnosticSource;
  engine: DiagnosticEngine;
  operation_completed: boolean;
  answer_verdict: StageVerdictValue;
  earliest_failing_stage: DiagnosticStageName | null;
  earliest_native_stage: string | null;
  reason_code: string | null;
  downstream_failing_stages: DiagnosticStageName[];
  unseen_before_stages: DiagnosticStageName[];
  confidence: "confirmed" | "suspected" | "insufficient_evidence" | "none";
  completed_op_with_wrong_answer: boolean;
  model_substituted: boolean;
  fallback_reason: string | null;
  failure_pattern: string;
  explanation: string;
}

export interface ReferenceCostBucket {
  attribution_kind: typeof RELEASE_B_ATTRIBUTION_KIND;
  customer_invoice: false;
  raw_record_count: number;
  unique_operation_count: number;
  replayed_duplicates_removed: number;
  unattributed_count: number;
  unpriced_operation_count: number;
  conflict_operation_ids: string[];
  total_reference_cost_usd: number;
  by_ledger_status: Record<LedgerStatus, number>;
  tokens: { input: number; output: number; cached: number };
}

export interface BillingDedupSummary extends ReferenceCostBucket {
  by_source: Partial<Record<DiagnosticSource, ReferenceCostBucket>>;
}

const LEDGER_STATUS_PRIORITY: Record<LedgerStatus, number> = {
  settled: 5,
  blocked: 4,
  released_unbilled: 4,
  unresolved: 3,
  reserved: 2,
  not_recorded: 1,
};

const SECRET_PATTERNS: readonly RegExp[] = [
  /\bsk-[A-Za-z0-9_-]{8,}/i,
  /\bAIza[0-9A-Za-z_-]{10,}/,
  /\bghp_[A-Za-z0-9]{10,}/,
  /\bxox[baprs]-[A-Za-z0-9-]{8,}/,
  /\bAKIA[0-9A-Z]{12,}/,
  /\bBearer\s+\S+/i,
  /\bvault:\/\//i,
  /https?:\/\/\S+/i,
  /(api[_-]?key|secret|token|password|authorization)\s*[:=]/i,
];

const MODEL_RE = /^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}$/;
const OP_ID_RE = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/;
const ID_RE = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/;
const NATIVE_STAGE_RE = /^[a-z][a-z0-9_]{0,63}$/;
const CONFIG_VERSION_RE = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$/;
const ROUTE_ALLOWED = new Set([
  "openrouter",
  "openrouter_standard",
  "google_byok",
  "anthropic_byok",
  "direct_google",
  "direct_anthropic",
  "redacted",
  "not_recorded",
]);
const FUNDING_ALLOWED = new Set([
  "anril_managed",
  "customer_byok",
  "redacted",
  "not_recorded",
]);
const RECORD_KEYS = new Set([
  "contract_version",
  "tenant_id",
  "trace_id",
  "turn_id",
  "source",
  "engine",
  "configuration_version",
  "record_version",
  "requested_model",
  "actual_model",
  "route_id",
  "funding_source",
  "timings_ms",
  "token_usage",
  "fallback_reason",
  "ledger_status",
  "billing_operation_id",
  "operation_completed",
  "stage_verdicts",
  "native_stages",
  "cost_usd_reference",
  "end_user_hash",
  "agent_id",
  "conversation_id",
  "message_id",
  "created_at",
  "attribution_kind",
]);
const BLIND_ITEM_KEYS = new Set([
  "contract_version",
  "tenant_id",
  "batch_id",
  "blind_id",
  "source",
  "record_version",
  "record_digest",
  "stage_verdicts",
  "created_at",
]);

const isObject = (v: unknown): v is Record<string, unknown> =>
  Boolean(v) && typeof v === "object" && !Array.isArray(v);
const isNonNegInt = (v: unknown): v is number =>
  typeof v === "number" && Number.isSafeInteger(v) && v >= 0;
const isNonNegNum = (v: unknown): v is number =>
  typeof v === "number" && Number.isFinite(v) && v >= 0;
const isIsoUtc = (v: unknown): v is string => {
  if (typeof v !== "string") return false;
  if (!/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)$/.test(v)) return false;
  const parsed = Date.parse(v);
  return Number.isFinite(parsed) && new Date(parsed).toISOString().slice(0, 19) === v.slice(0, 19);
};

export function containsSecretLikeText(value: string): boolean {
  return SECRET_PATTERNS.some((re) => re.test(value));
}

const safeId = (v: unknown): v is string =>
  typeof v === "string" && ID_RE.test(v) && !containsSecretLikeText(v);

const safeOptionalId = (v: unknown): v is string | null => v === null || safeId(v);
const safeOptionalModel = (v: unknown): v is string | null =>
  v === null || (typeof v === "string" && MODEL_RE.test(v) && !containsSecretLikeText(v));
const safeOptionalReason = (v: unknown): v is string | null =>
  v === null || (typeof v === "string" && FAILURE_REASON_CODES.has(v) && !containsSecretLikeText(v));
const safeRoute = (v: unknown): v is string =>
  typeof v === "string" &&
  !containsSecretLikeText(v) &&
  (ROUTE_ALLOWED.has(v) || /^route:[a-z][a-z0-9_-]{0,31}$/.test(v));

export function getSourceBadge(source: DiagnosticSource): SourceBadge {
  return SOURCE_BADGE[source];
}

export function getVerdictBadge(verdict: StageVerdictValue): VerdictBadge {
  return VERDICT_BADGE[verdict];
}

export function getLedgerStatusBadge(status: LedgerStatus): LedgerStatusBadge {
  return LEDGER_STATUS_BADGE[status];
}

export function parseDiagnosticRecord(raw: unknown): DiagnosticRecord | null {
  if (!isObject(raw)) return null;
  if (Object.keys(raw).some((k) => !RECORD_KEYS.has(k))) return null;
  if (raw.contract_version !== RELEASE_B_CONTRACT_VERSION) return null;
  if (raw.attribution_kind !== RELEASE_B_ATTRIBUTION_KIND) return null;
  if (!safeId(raw.tenant_id) || !safeId(raw.trace_id) || !safeId(raw.turn_id)) return null;
  if (!DIAGNOSTIC_SOURCES.includes(raw.source as DiagnosticSource)) return null;
  if (!DIAGNOSTIC_ENGINES.includes(raw.engine as DiagnosticEngine)) return null;
  if (
    raw.configuration_version !== null &&
    (typeof raw.configuration_version !== "string" ||
      !CONFIG_VERSION_RE.test(raw.configuration_version) ||
      containsSecretLikeText(raw.configuration_version))
  ) {
    return null;
  }
  if (!isNonNegInt(raw.record_version) || raw.record_version < 1) return null;
  if (!safeOptionalModel(raw.requested_model) || !safeOptionalModel(raw.actual_model)) return null;
  if (!safeRoute(raw.route_id)) return null;
  if (typeof raw.funding_source !== "string" || !FUNDING_ALLOWED.has(raw.funding_source)) return null;
  if (!safeOptionalReason(raw.fallback_reason)) return null;
  if (!LEDGER_STATUSES.includes(raw.ledger_status as LedgerStatus)) return null;
  if (
    raw.billing_operation_id !== null &&
    (typeof raw.billing_operation_id !== "string" ||
      !OP_ID_RE.test(raw.billing_operation_id) ||
      containsSecretLikeText(raw.billing_operation_id))
  ) {
    return null;
  }
  if (typeof raw.operation_completed !== "boolean") return null;
  if (raw.cost_usd_reference !== null && !isNonNegNum(raw.cost_usd_reference)) return null;
  if (
    !safeOptionalId(raw.end_user_hash) ||
    !safeOptionalId(raw.agent_id) ||
    !safeOptionalId(raw.conversation_id) ||
    !safeOptionalId(raw.message_id)
  ) {
    return null;
  }
  if (!isIsoUtc(raw.created_at)) return null;

  if (!isObject(raw.timings_ms)) return null;
  const timings: Record<string, number | null> = {};
  for (const [k, v] of Object.entries(raw.timings_ms)) {
    if (!NATIVE_STAGE_RE.test(k) || containsSecretLikeText(k)) return null;
    if (v !== null && !isNonNegNum(v)) return null;
    timings[k] = v;
  }

  if (!isObject(raw.token_usage)) return null;
  const rawUsage = raw.token_usage;
  const tKeys = Object.keys(rawUsage);
  if (tKeys.length !== 3 || !["input", "output", "cached"].every((k) => k in rawUsage)) {
    return null;
  }
  const usage: TokenUsage = {
    input: rawUsage.input === null ? null : isNonNegInt(rawUsage.input) ? rawUsage.input : -1,
    output: rawUsage.output === null ? null : isNonNegInt(rawUsage.output) ? rawUsage.output : -1,
    cached: rawUsage.cached === null ? null : isNonNegInt(rawUsage.cached) ? rawUsage.cached : -1,
  };
  if (usage.input === -1 || usage.output === -1 || usage.cached === -1) return null;

  if (!isObject(raw.stage_verdicts)) return null;
  if (Object.keys(raw.stage_verdicts).length !== DIAGNOSTIC_STAGES.length) return null;
  const stageVerdicts = {} as Record<DiagnosticStageName, DiagnosticStageVerdict>;
  for (const stage of DIAGNOSTIC_STAGES) {
    const entry = raw.stage_verdicts[stage];
    if (!isObject(entry)) return null;
    if (Object.keys(entry).some((k) => !["verdict", "native_stage", "reason_code", "memory_ids"].includes(k))) {
      return null;
    }
    if (!STAGE_VERDICTS.includes(entry.verdict as StageVerdictValue)) return null;
    if (
      entry.native_stage !== null &&
      (typeof entry.native_stage !== "string" ||
        !NATIVE_STAGE_RE.test(entry.native_stage) ||
        containsSecretLikeText(entry.native_stage))
    ) {
      return null;
    }
    if (!safeOptionalReason(entry.reason_code)) return null;
    if (!Array.isArray(entry.memory_ids) || !entry.memory_ids.every(safeId)) return null;
    stageVerdicts[stage] = {
      verdict: entry.verdict as StageVerdictValue,
      native_stage: entry.native_stage,
      reason_code: entry.reason_code,
      memory_ids: [...entry.memory_ids],
    };
  }

  if (!Array.isArray(raw.native_stages)) return null;
  const nativeStages: NativeStageEvent[] = [];
  for (const item of raw.native_stages) {
    if (!isObject(item)) return null;
    if (Object.keys(item).some((k) => !["stage", "verdict", "latency_ms", "reason_code"].includes(k))) {
      return null;
    }
    if (typeof item.stage !== "string" || !NATIVE_STAGE_RE.test(item.stage) || containsSecretLikeText(item.stage)) {
      return null;
    }
    if (!STAGE_VERDICTS.includes(item.verdict as StageVerdictValue)) return null;
    if (item.latency_ms !== null && !isNonNegNum(item.latency_ms)) return null;
    if (!safeOptionalReason(item.reason_code)) return null;
    nativeStages.push({
      stage: item.stage,
      verdict: item.verdict as StageVerdictValue,
      latency_ms: item.latency_ms,
      reason_code: item.reason_code,
    });
  }

  return {
    contract_version: RELEASE_B_CONTRACT_VERSION,
    tenant_id: raw.tenant_id,
    trace_id: raw.trace_id,
    turn_id: raw.turn_id,
    source: raw.source as DiagnosticSource,
    engine: raw.engine as DiagnosticEngine,
    configuration_version: raw.configuration_version as string | null,
    record_version: raw.record_version,
    requested_model: raw.requested_model as string | null,
    actual_model: raw.actual_model as string | null,
    route_id: raw.route_id,
    funding_source: raw.funding_source,
    timings_ms: timings,
    token_usage: usage,
    fallback_reason: raw.fallback_reason as string | null,
    ledger_status: raw.ledger_status as LedgerStatus,
    billing_operation_id: raw.billing_operation_id as string | null,
    operation_completed: raw.operation_completed,
    stage_verdicts: stageVerdicts,
    native_stages: nativeStages,
    cost_usd_reference: raw.cost_usd_reference as number | null,
    end_user_hash: raw.end_user_hash as string | null,
    agent_id: raw.agent_id as string | null,
    conversation_id: raw.conversation_id as string | null,
    message_id: raw.message_id as string | null,
    created_at: raw.created_at,
    attribution_kind: RELEASE_B_ATTRIBUTION_KIND,
  };
}

/** Strict parser for blind batch items. Rejects any leaked engine, model, route, funding, or trace field. */
export function parseBlindBatchItem(raw: unknown): BlindBatchItem | null {
  if (!isObject(raw)) return null;
  if (Object.keys(raw).some((k) => !BLIND_ITEM_KEYS.has(k))) return null;
  if (raw.contract_version !== RELEASE_B_CONTRACT_VERSION) return null;
  if (!safeId(raw.tenant_id) || !safeId(raw.batch_id) || !safeId(raw.blind_id)) return null;
  if (!raw.blind_id.startsWith("bld_")) return null;
  if (!DIAGNOSTIC_SOURCES.includes(raw.source as DiagnosticSource)) return null;
  if (!isNonNegInt(raw.record_version) || raw.record_version < 1) return null;
  if (typeof raw.record_digest !== "string" || !/^[a-f0-9]{64}$/.test(raw.record_digest)) return null;
  if (!isIsoUtc(raw.created_at)) return null;
  if (!isObject(raw.stage_verdicts) || Object.keys(raw.stage_verdicts).length !== DIAGNOSTIC_STAGES.length) {
    return null;
  }
  const verdicts = {} as Record<DiagnosticStageName, BlindStageVerdict>;
  for (const stage of DIAGNOSTIC_STAGES) {
    const entry = raw.stage_verdicts[stage];
    if (!isObject(entry) || Object.keys(entry).some((k) => k !== "verdict" && k !== "reason_code")) {
      return null;
    }
    if (!STAGE_VERDICTS.includes(entry.verdict as StageVerdictValue)) return null;
    if (!safeOptionalReason(entry.reason_code)) return null;
    verdicts[stage] = {
      verdict: entry.verdict as StageVerdictValue,
      reason_code: entry.reason_code as string | null,
    };
  }
  return {
    contract_version: RELEASE_B_CONTRACT_VERSION,
    tenant_id: raw.tenant_id,
    batch_id: raw.batch_id,
    blind_id: raw.blind_id,
    source: raw.source as DiagnosticSource,
    record_version: raw.record_version,
    record_digest: raw.record_digest,
    stage_verdicts: verdicts,
    created_at: raw.created_at,
  };
}

function selectAuthoritative(existing: DiagnosticRecord, candidate: DiagnosticRecord): DiagnosticRecord {
  const existingRank = LEDGER_STATUS_PRIORITY[existing.ledger_status];
  const candidateRank = LEDGER_STATUS_PRIORITY[candidate.ledger_status];
  if (candidateRank !== existingRank) return candidateRank > existingRank ? candidate : existing;
  if (candidate.created_at !== existing.created_at) {
    return candidate.created_at > existing.created_at ? candidate : existing;
  }
  if (candidate.record_version !== existing.record_version) {
    return candidate.record_version > existing.record_version ? candidate : existing;
  }
  return existing;
}

export function dedupeBillingOperations(records: readonly DiagnosticRecord[]): {
  records: DiagnosticRecord[];
  replayedDuplicatesRemoved: number;
  conflictOperationIds: string[];
} {
  const byOp = new Map<string, DiagnosticRecord>();
  const costsByOp = new Map<string, Set<number>>();
  const opIdByKey = new Map<string, string>();
  const unattributed: DiagnosticRecord[] = [];
  let duplicatesRemoved = 0;

  for (const record of records) {
    if (record.billing_operation_id === null) {
      unattributed.push(record);
      continue;
    }
    const key = `${record.tenant_id}\0${record.billing_operation_id}`;
    opIdByKey.set(key, record.billing_operation_id);
    if (record.cost_usd_reference !== null) {
      let seen = costsByOp.get(key);
      if (!seen) {
        seen = new Set<number>();
        costsByOp.set(key, seen);
      }
      seen.add(Number(record.cost_usd_reference.toFixed(12)));
    }
    const existing = byOp.get(key);
    if (existing) {
      duplicatesRemoved += 1;
      byOp.set(key, selectAuthoritative(existing, record));
    } else {
      byOp.set(key, record);
    }
  }

  const conflictOperationIds: string[] = [];
  costsByOp.forEach((seen, key) => {
    if (seen.size > 1) conflictOperationIds.push(opIdByKey.get(key)!);
  });
  conflictOperationIds.sort();

  return {
    records: [...Array.from(byOp.values()), ...unattributed],
    replayedDuplicatesRemoved: duplicatesRemoved,
    conflictOperationIds,
  };
}

function summarizeBucket(records: readonly DiagnosticRecord[]): ReferenceCostBucket {
  const { records: deduped, replayedDuplicatesRemoved, conflictOperationIds } = dedupeBillingOperations(records);
  const byStatus: Record<LedgerStatus, number> = {
    settled: 0,
    reserved: 0,
    unresolved: 0,
    released_unbilled: 0,
    blocked: 0,
    not_recorded: 0,
  };
  const tokens = { input: 0, output: 0, cached: 0 };
  let totalUsd = 0;
  let unpricedOps = 0;
  let unattributedCount = 0;

  for (const record of deduped) {
    byStatus[record.ledger_status] += 1;
    if (record.billing_operation_id === null) unattributedCount += 1;
    tokens.input += record.token_usage.input ?? 0;
    tokens.output += record.token_usage.output ?? 0;
    tokens.cached += record.token_usage.cached ?? 0;
    if (record.ledger_status === "released_unbilled" || record.ledger_status === "blocked") continue;
    if (record.cost_usd_reference === null) {
      unpricedOps += 1;
    } else {
      totalUsd += record.cost_usd_reference;
    }
  }

  return {
    attribution_kind: RELEASE_B_ATTRIBUTION_KIND,
    customer_invoice: false,
    raw_record_count: records.length,
    unique_operation_count: deduped.length,
    replayed_duplicates_removed: replayedDuplicatesRemoved,
    unattributed_count: unattributedCount,
    unpriced_operation_count: unpricedOps,
    conflict_operation_ids: conflictOperationIds,
    total_reference_cost_usd: Number(totalUsd.toFixed(12)),
    by_ledger_status: byStatus,
    tokens,
  };
}

export function summarizeReferenceCost(
  records: readonly DiagnosticRecord[],
  tenantId?: string,
): BillingDedupSummary {
  const scoped = tenantId ? records.filter((r) => r.tenant_id === tenantId) : records;
  const overall = summarizeBucket(scoped);
  const bySource: Partial<Record<DiagnosticSource, ReferenceCostBucket>> = {};
  for (const source of DIAGNOSTIC_SOURCES) {
    const group = scoped.filter((r) => r.source === source);
    if (group.length > 0) bySource[source] = summarizeBucket(group);
  }
  return { ...overall, by_source: bySource };
}

function classifyFailurePattern(
  record: DiagnosticRecord,
  earliestStage: DiagnosticStageName | null,
  reasonCode: string | null,
): string {
  if (reasonCode === "provider_unavailable" || record.fallback_reason === "provider_unavailable") {
    if (
      earliestStage !== null ||
      record.ledger_status === "blocked" ||
      record.ledger_status === "unresolved" ||
      record.ledger_status === "released_unbilled"
    ) {
      return "provider_unavailable";
    }
  }
  if (earliestStage === null) {
    if (DIAGNOSTIC_STAGES.some((s) => record.stage_verdicts[s].verdict === "inconclusive")) {
      return "inconclusive";
    }
    if (record.ledger_status === "unresolved") return "unresolved_outcome";
    return "no_failure_recorded";
  }
  if (reasonCode === "stale_retrieval" || reasonCode === "retrieval_stale") return "stale_retrieval";
  if (reasonCode === "rejected_proposal" || reasonCode === "validation_rejected") return "rejected_proposal";
  if (reasonCode === "missing_memory" || reasonCode === "retrieval_empty") return "missing_memory";
  switch (earliestStage) {
    case "write_eligibility":
      return "eligibility_blocked";
    case "extraction":
      return "missing_memory";
    case "validation":
      return "rejected_proposal";
    case "storage":
      return "storage_unavailable";
    case "retrieval":
      return "missing_memory";
    case "prompt_inclusion":
      return "prompt_omitted_memory";
    case "interpretation":
      return "interpretation_error";
    case "final_answer":
      return record.operation_completed ? "wrong_answer_after_completed_op" : "wrong_answer";
    case "language":
      return "language_mismatch";
  }
}

export function summarizeDiagnostics(record: DiagnosticRecord): DiagnosticSummary {
  const answerVerdict = record.stage_verdicts.final_answer.verdict;
  const modelSubstituted = Boolean(
    record.requested_model && record.actual_model && record.requested_model !== record.actual_model,
  );
  const failIndex = DIAGNOSTIC_STAGES.findIndex((s) => record.stage_verdicts[s].verdict === "fail");

  if (failIndex < 0) {
    const pattern = classifyFailurePattern(record, null, record.fallback_reason);
    let explanation = "No failing stage recorded.";
    let confidence: DiagnosticSummary["confidence"] = "none";
    if (pattern === "inconclusive") {
      explanation = "No stage is proven failed, but one or more stages are inconclusive.";
      confidence = "insufficient_evidence";
    } else if (pattern === "provider_unavailable") {
      explanation = "Provider was unavailable; no stage passed with a confirmed answer.";
      confidence = "suspected";
    } else if (pattern === "unresolved_outcome") {
      explanation = "Ledger outcome is unresolved; no stage failure is confirmed.";
      confidence = "insufficient_evidence";
    } else if (answerVerdict === "not_evaluated" && record.operation_completed) {
      explanation =
        "Operation completed, but final_answer is not evaluated. Completion never implies answer correctness.";
    }
    return {
      tenant_id: record.tenant_id,
      trace_id: record.trace_id,
      turn_id: record.turn_id,
      source: record.source,
      engine: record.engine,
      operation_completed: record.operation_completed,
      answer_verdict: answerVerdict,
      earliest_failing_stage: null,
      earliest_native_stage: null,
      reason_code: record.fallback_reason,
      downstream_failing_stages: [],
      unseen_before_stages: [],
      confidence,
      completed_op_with_wrong_answer: false,
      model_substituted: modelSubstituted,
      fallback_reason: record.fallback_reason,
      failure_pattern: pattern,
      explanation,
    };
  }

  const earliest = DIAGNOSTIC_STAGES[failIndex];
  const verdict = record.stage_verdicts[earliest];
  const unseenBefore = DIAGNOSTIC_STAGES.slice(0, failIndex).filter((s) => {
    const v = record.stage_verdicts[s].verdict;
    return v === "not_recorded" || v === "not_evaluated" || v === "inconclusive";
  });
  const downstream = DIAGNOSTIC_STAGES.slice(failIndex + 1).filter(
    (s) => record.stage_verdicts[s].verdict === "fail",
  );
  const confidence: DiagnosticSummary["confidence"] = unseenBefore.length === 0 ? "confirmed" : "suspected";
  const reason = verdict.reason_code ?? record.fallback_reason;
  const pattern = classifyFailurePattern(record, earliest, reason);
  const completedWrong = record.operation_completed && answerVerdict === "fail";

  const stageLabel = DIAGNOSTIC_STAGE_LABEL[earliest];
  const nativeSuffix = verdict.native_stage ? ` (native stage: ${verdict.native_stage})` : "";
  const reasonSuffix = reason ? ` Reason: ${reason}.` : "";
  let explanation =
    completedWrong && earliest === "final_answer"
      ? `Operation completed, but ${stageLabel}${nativeSuffix} failed.${reasonSuffix}`
      : `Earliest proven failure is ${stageLabel}${nativeSuffix}.${reasonSuffix}`;
  if (unseenBefore.length > 0) {
    explanation += ` Earlier stages not fully verified: ${unseenBefore.map((s) => DIAGNOSTIC_STAGE_LABEL[s]).join(", ")}.`;
  }

  return {
    tenant_id: record.tenant_id,
    trace_id: record.trace_id,
    turn_id: record.turn_id,
    source: record.source,
    engine: record.engine,
    operation_completed: record.operation_completed,
    answer_verdict: answerVerdict,
    earliest_failing_stage: earliest,
    earliest_native_stage: verdict.native_stage,
    reason_code: reason,
    downstream_failing_stages: downstream,
    unseen_before_stages: unseenBefore,
    confidence,
    completed_op_with_wrong_answer: completedWrong,
    model_substituted: modelSubstituted,
    fallback_reason: record.fallback_reason,
    failure_pattern: pattern,
    explanation,
  };
}

export function describeFailureStage(summary: DiagnosticSummary): string {
  return summary.explanation;
}

// --- Release B v2 End-to-End Integration helpers (9 failure categories + envelopes) ---

export const FAILURE_CATEGORIES = [
  "conversation_understanding",
  "memory_writing",
  "validation",
  "storage",
  "retrieval",
  "context_assembly",
  "reply_generation",
  "provider_transport",
  "spending_protection",
] as const;
export type FailureCategory = (typeof FAILURE_CATEGORIES)[number];

export const FAILURE_CATEGORY_LABEL: Record<FailureCategory, string> = {
  conversation_understanding: "Conversation understanding",
  memory_writing: "Memory writing",
  validation: "Validation",
  storage: "Storage",
  retrieval: "Retrieval",
  context_assembly: "Context assembly",
  reply_generation: "Reply generation",
  provider_transport: "Provider transport",
  spending_protection: "Spending protection",
};

const SPENDING_REASON_CODES = new Set([
  "budget_blocked",
  "spend_blocked",
  "spend_refused",
  "ledger_unresolved",
]);
const TRANSPORT_REASON_CODES = new Set([
  "provider_unavailable",
  "provider_error",
  "route_unavailable",
  "credential_unavailable",
  "embedding_unavailable",
  "rate_limited",
  "timeout",
  "writer_rate_limited",
  "model_mismatch",
  "wrong_model_returned",
  "fallback_used",
  "output_truncated",
  "truncated_output",
]);
const CONTEXT_REASON_CODES = new Set([
  "prompt_omitted_memory",
  "context_assembly_failed",
  "no_context",
]);
const UNDERSTANDING_REASON_CODES = new Set([
  "eligibility_blocked",
  "eligibility_skipped",
  "deletion_request",
  "empty",
  "filler",
  "symbols_only",
  "unsafe_or_oversized",
]);
const STAGE_TO_FAILURE_CATEGORY: Record<DiagnosticStageName, FailureCategory> = {
  write_eligibility: "conversation_understanding",
  extraction: "memory_writing",
  validation: "validation",
  storage: "storage",
  retrieval: "retrieval",
  prompt_inclusion: "context_assembly",
  interpretation: "reply_generation",
  final_answer: "reply_generation",
  language: "reply_generation",
};

export function deriveFailureCategory(record: DiagnosticRecord): FailureCategory | null {
  const summary = summarizeDiagnostics(record);
  const reason = summary.reason_code;
  const earliest = summary.earliest_failing_stage;
  if ((reason && SPENDING_REASON_CODES.has(reason)) || record.ledger_status === "blocked") {
    return "spending_protection";
  }
  if (reason && TRANSPORT_REASON_CODES.has(reason)) {
    return "provider_transport";
  }
  if (earliest !== null) {
    return STAGE_TO_FAILURE_CATEGORY[earliest];
  }
  if (reason && CONTEXT_REASON_CODES.has(reason)) {
    return "context_assembly";
  }
  if (reason && UNDERSTANDING_REASON_CODES.has(reason)) {
    return "conversation_understanding";
  }
  return null;
}

export const QUEUE_STATUSES = [
  "inline",
  "queued",
  "deferred",
  "dropped",
  "completed",
  "failed",
  "not_recorded",
] as const;
export type QueueStatus = (typeof QUEUE_STATUSES)[number];

export interface DiagnosticMetadata {
  requested_engine?: DiagnosticEngine;
  preset_id?: string;
  writer_mode?: string;
  extraction_timing?: string;
  memory_outcomes?: { add: number; update: number; delete: number; noop: number };
  retrieved_evidence_count?: number;
  retrieved_evidence_ids?: string[];
  fallback_attempts?: number;
  queue_status?: QueueStatus;
  reserved_cost_usd_reference?: number;
  credential_owner?: string;
}

export interface DiagnosticItemEnvelope {
  record: DiagnosticRecord;
  summary: DiagnosticSummary;
  failure_category: FailureCategory | null;
  metadata: DiagnosticMetadata;
  record_digest: string;
}

export interface ReleaseBBucketSummary extends ReferenceCostBucket {
  failure_breakdown: Record<FailureCategory, number>;
  verdict_counts: Record<StageVerdictValue, number>;
  confirmed_cost_usd_reference: number;
  reserved_or_uncertain_cost_usd_reference: number;
}

export interface ReleaseBSummaryResponse extends ReleaseBBucketSummary {
  contract_version: typeof RELEASE_B_CONTRACT_VERSION;
  tenant_id: string;
  source_filter: DiagnosticSource | null;
  sources_present: DiagnosticSource[];
  has_simulated_data: boolean;
  by_source: Partial<Record<DiagnosticSource, ReleaseBBucketSummary>>;
}

const META_TOKEN_RE = /^[a-z][a-z0-9_-]{0,47}$/;
const META_ALLOWED_KEYS = new Set([
  "requested_engine",
  "preset_id",
  "writer_mode",
  "extraction_timing",
  "memory_outcomes",
  "retrieved_evidence_count",
  "retrieved_evidence_ids",
  "fallback_attempts",
  "queue_status",
  "reserved_cost_usd_reference",
  "credential_owner",
]);

export function parseDiagnosticMetadata(raw: unknown): DiagnosticMetadata | null {
  if (!isObject(raw)) return null;
  if (Object.keys(raw).some((k) => !META_ALLOWED_KEYS.has(k))) return null;
  const out: DiagnosticMetadata = {};
  if (raw.requested_engine !== undefined) {
    if (!DIAGNOSTIC_ENGINES.includes(raw.requested_engine as DiagnosticEngine)) return null;
    out.requested_engine = raw.requested_engine as DiagnosticEngine;
  }
  for (const key of ["preset_id", "writer_mode", "extraction_timing"] as const) {
    if (raw[key] !== undefined) {
      if (typeof raw[key] !== "string" || !META_TOKEN_RE.test(raw[key]) || containsSecretLikeText(raw[key])) {
        return null;
      }
      out[key] = raw[key];
    }
  }
  if (raw.memory_outcomes !== undefined) {
    if (!isObject(raw.memory_outcomes)) return null;
    const keys = Object.keys(raw.memory_outcomes);
    if (keys.some((k) => !["add", "update", "delete", "noop"].includes(k))) return null;
    const mo = { add: 0, update: 0, delete: 0, noop: 0 };
    for (const k of ["add", "update", "delete", "noop"] as const) {
      const v = raw.memory_outcomes[k] ?? 0;
      if (!isNonNegInt(v)) return null;
      mo[k] = v;
    }
    out.memory_outcomes = mo;
  }
  if (raw.retrieved_evidence_count !== undefined) {
    if (!isNonNegInt(raw.retrieved_evidence_count)) return null;
    out.retrieved_evidence_count = raw.retrieved_evidence_count;
  }
  if (raw.retrieved_evidence_ids !== undefined) {
    if (!Array.isArray(raw.retrieved_evidence_ids) || raw.retrieved_evidence_ids.length > 20) return null;
    if (!raw.retrieved_evidence_ids.every(safeId)) return null;
    out.retrieved_evidence_ids = [...raw.retrieved_evidence_ids];
  }
  if (raw.fallback_attempts !== undefined) {
    if (!isNonNegInt(raw.fallback_attempts)) return null;
    out.fallback_attempts = raw.fallback_attempts;
  }
  if (raw.queue_status !== undefined) {
    if (!QUEUE_STATUSES.includes(raw.queue_status as QueueStatus)) return null;
    out.queue_status = raw.queue_status as QueueStatus;
  }
  if (raw.reserved_cost_usd_reference !== undefined) {
    if (!isNonNegNum(raw.reserved_cost_usd_reference)) return null;
    out.reserved_cost_usd_reference = raw.reserved_cost_usd_reference;
  }
  if (raw.credential_owner !== undefined) {
    if (typeof raw.credential_owner !== "string" || !FUNDING_ALLOWED.has(raw.credential_owner)) return null;
    out.credential_owner = raw.credential_owner;
  }
  return out;
}

export function parseDiagnosticEnvelope(raw: unknown): DiagnosticItemEnvelope | null {
  if (!isObject(raw)) return null;
  const record = parseDiagnosticRecord(raw.record);
  if (!record) return null;
  if (typeof raw.record_digest !== "string" || !/^[a-f0-9]{64}$/.test(raw.record_digest)) return null;
  const metadata = parseDiagnosticMetadata(raw.metadata ?? {});
  if (!metadata) return null;
  const rawCat = raw.failure_category;
  const failureCategory: FailureCategory | null =
    rawCat === null || rawCat === undefined
      ? null
      : FAILURE_CATEGORIES.includes(rawCat as FailureCategory)
        ? (rawCat as FailureCategory)
        : (null as unknown as FailureCategory);
  if (rawCat !== null && rawCat !== undefined && !FAILURE_CATEGORIES.includes(rawCat as FailureCategory)) {
    return null;
  }
  // Recompute summary locally so client UI never trusts unvalidated text.
  const summary = summarizeDiagnostics(record);
  return {
    record,
    summary,
    failure_category: failureCategory ?? deriveFailureCategory(record),
    metadata,
    record_digest: raw.record_digest,
  };
}

function parseBucketSummary(raw: unknown): ReleaseBBucketSummary | null {
  if (!isObject(raw)) return null;
  if (raw.attribution_kind !== RELEASE_B_ATTRIBUTION_KIND) return null;
  if (raw.customer_invoice !== false) return null;
  if (
    !isNonNegInt(raw.raw_record_count) ||
    !isNonNegInt(raw.unique_operation_count) ||
    !isNonNegInt(raw.replayed_duplicates_removed) ||
    !isNonNegInt(raw.unattributed_count) ||
    !isNonNegInt(raw.unpriced_operation_count) ||
    !isNonNegNum(raw.total_reference_cost_usd) ||
    !isNonNegNum(raw.confirmed_cost_usd_reference) ||
    !isNonNegNum(raw.reserved_or_uncertain_cost_usd_reference)
  ) {
    return null;
  }
  if (!Array.isArray(raw.conflict_operation_ids) || !raw.conflict_operation_ids.every(safeId)) return null;
  if (!isObject(raw.tokens) || !isNonNegInt(raw.tokens.input) || !isNonNegInt(raw.tokens.output) || !isNonNegInt(raw.tokens.cached)) {
    return null;
  }
  if (!isObject(raw.by_ledger_status)) return null;
  const byLedger = {} as Record<LedgerStatus, number>;
  for (const s of LEDGER_STATUSES) {
    if (!isNonNegInt(raw.by_ledger_status[s])) return null;
    byLedger[s] = raw.by_ledger_status[s];
  }
  if (!isObject(raw.failure_breakdown)) return null;
  const failures = {} as Record<FailureCategory, number>;
  for (const cat of FAILURE_CATEGORIES) {
    if (!isNonNegInt(raw.failure_breakdown[cat])) return null;
    failures[cat] = raw.failure_breakdown[cat];
  }
  if (!isObject(raw.verdict_counts)) return null;
  const verdicts = {} as Record<StageVerdictValue, number>;
  for (const v of STAGE_VERDICTS) {
    if (!isNonNegInt(raw.verdict_counts[v])) return null;
    verdicts[v] = raw.verdict_counts[v];
  }
  return {
    attribution_kind: RELEASE_B_ATTRIBUTION_KIND,
    customer_invoice: false,
    raw_record_count: raw.raw_record_count,
    unique_operation_count: raw.unique_operation_count,
    replayed_duplicates_removed: raw.replayed_duplicates_removed,
    unattributed_count: raw.unattributed_count,
    unpriced_operation_count: raw.unpriced_operation_count,
    conflict_operation_ids: [...raw.conflict_operation_ids],
    total_reference_cost_usd: raw.total_reference_cost_usd,
    confirmed_cost_usd_reference: raw.confirmed_cost_usd_reference,
    reserved_or_uncertain_cost_usd_reference: raw.reserved_or_uncertain_cost_usd_reference,
    by_ledger_status: byLedger,
    tokens: { input: raw.tokens.input, output: raw.tokens.output, cached: raw.tokens.cached },
    failure_breakdown: failures,
    verdict_counts: verdicts,
  };
}

export function parseReleaseBSummary(raw: unknown): ReleaseBSummaryResponse | null {
  if (!isObject(raw)) return null;
  if (raw.contract_version !== RELEASE_B_CONTRACT_VERSION) return null;
  if (!safeId(raw.tenant_id)) return null;
  if (raw.source_filter !== null && !DIAGNOSTIC_SOURCES.includes(raw.source_filter as DiagnosticSource)) return null;
  if (!Array.isArray(raw.sources_present) || !raw.sources_present.every((s) => DIAGNOSTIC_SOURCES.includes(s as DiagnosticSource))) {
    return null;
  }
  if (typeof raw.has_simulated_data !== "boolean") return null;
  const overall = parseBucketSummary(raw);
  if (!overall) return null;
  if (!isObject(raw.by_source)) return null;
  const bySource: Partial<Record<DiagnosticSource, ReleaseBBucketSummary>> = {};
  for (const [k, v] of Object.entries(raw.by_source)) {
    if (!DIAGNOSTIC_SOURCES.includes(k as DiagnosticSource)) return null;
    const parsed = parseBucketSummary(v);
    if (!parsed) return null;
    bySource[k as DiagnosticSource] = parsed;
  }
  return {
    ...overall,
    contract_version: RELEASE_B_CONTRACT_VERSION,
    tenant_id: raw.tenant_id,
    source_filter: raw.source_filter as DiagnosticSource | null,
    sources_present: [...(raw.sources_present as DiagnosticSource[])],
    has_simulated_data: raw.has_simulated_data,
    by_source: bySource,
  };
}
