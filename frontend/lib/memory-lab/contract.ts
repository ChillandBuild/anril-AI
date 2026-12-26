// Memory Lab data contract. Read-only: the dashboard never writes back to an engine, a ledger or a result file.
//
// Two rules hold everywhere:
//  1. A value the source did not record is `null`, and the screen says "Not evaluated" or "Not recorded".
//     It is never 0 and never a pass.
//  2. Every record says where it came from (`provenance`). Records of different provenance are never added together.

export const CONTRACT_VERSION = "memory-lab-1";

/** Where numbers come from. Never merged into one score. */
export type Provenance =
  | "offline_simulated" // real engine code, scripted writer: measures the pipeline, never a model
  | "real_model" // a real model answered during an evaluation
  | "production" // live traffic, kept separate from evaluations
  | "synthetic_demo"; // made up for this dashboard, to show and test screens

/** Where the chat itself happened, which is a different question from how it was tested. null = the source does not say. */
export type ChatSource =
  | "playground" // a dashboard login chatting as "You" or as one of its test customers
  | "connected_api" // a real person in a client's own app, through the public chat API
  | "test_set"; // written for a test; nobody had this chat

export type Engine = "ninai" | "mem0_oss" | "legacy";
export type Language = "ta" | "ta-en" | "en" | "mixed";
export type MemoryCategory = "semantic" | "episodic" | "procedural";

/** Who a record belongs to. Every selector needs a tenantId; there is no "all tenants" read. */
export interface TenantScope {
  tenantId: string;
  agentId: string | null;
}

export interface Tenant {
  id: string;
  name: string;
  agents: { id: string; name: string }[];
  /** false = shared engine tests that belong to no client. */
  isClient: boolean;
}

// ---------------------------------------------------------------- metrics

/** A count or ratio that can always explain itself. */
export interface Metric {
  id: string;
  label: string;
  definition: string;
  /** null = not evaluated; then `missingReason` says why. */
  numerator: number | null;
  denominator: number | null;
  unit: "ratio" | "count" | "inr" | "usd" | "ms" | "seconds" | "tokens";
  source: string;
  provenance: Provenance;
  missingReason: string | null;
  /** Cases behind the number that did not pass, for drill-down. */
  failingCaseIds: string[];
}

// ---------------------------------------------------------------- pipeline

export const NINAI_STAGES = [
  "incoming_message", "eligibility", "context_assembly", "writer", "proposals", "evidence_validation",
  "certainty_validation", "correction_handling", "conflict_reconciliation", "storage", "embedding",
  "retrieval", "reply_context", "reply_generation", "reply_validation", "final_reply",
] as const;

/** Mem0's own path, as its adapter runs it. It is never drawn as Ninai's. */
export const MEM0_STAGES = [
  "incoming_message", "scope_check", "native_extraction", "exact_text_dedup", "embedding", "storage",
  "advisory_classification", "native_search", "reply_context", "reply_generation", "reply_validation", "final_reply",
] as const;

export type NinaiStage = (typeof NINAI_STAGES)[number];
export type Mem0Stage = (typeof MEM0_STAGES)[number];
export type StageId = NinaiStage | Mem0Stage;

export type StageStatus = "passed" | "failed" | "warning" | "skipped" | "not_instrumented" | "not_applicable";

export interface Tokens {
  input: number | null;
  output: number | null;
  cached: number | null;
}

/** One stage for one message (or one case, when the source only recorded the case). */
export interface StageEvent {
  stage: StageId;
  status: StageStatus;
  /** Plain-language line on what happened. null = nothing recorded. */
  summary: string | null;
  input: string | null;
  output: string | null;
  evidence: EvidenceRef[];
  modelId: string | null;
  latencyMs: number | null;
  tokens: Tokens | null;
  costInr: number | null;
  retries: number | null;
  error: string | null;
  decision: string | null;
  rejectionReason: string | null;
  billingOperationId: string | null;
  at: string | null;
}

export interface EvidenceRef {
  messageId: string;
  /** Exact quote, original Unicode, not normalised. */
  quote: string | null;
}

// ---------------------------------------------------------------- memories

export type MemoryStatus = "active" | "tentative" | "conflicted" | "superseded" | "deleted" | "rejected" | "proposed";

export interface MemoryVersion {
  value: string;
  at: string | null;
  messageId: string | null;
}

export interface MemoryRecord {
  id: string;
  scope: TenantScope;
  userId: string | null;
  conversationId: string | null;
  engine: Engine;
  /** Mem0's own id, unchanged. null for Ninai. */
  nativeId: string | null;
  /** Mem0 has no category unless its advisory classifier ran: null means the engine gave none. */
  category: MemoryCategory | null;
  kind: string | null;
  subject: string | null;
  text: string;
  certainty: string | null;
  status: MemoryStatus;
  evidence: EvidenceRef[];
  createdAt: string | null;
  updatedAt: string | null;
  effectiveAt: string | null;
  expiresAt: string | null;
  duration: string | null;
  supersededBy: string | null;
  supersedes: string | null;
  previousVersions: MemoryVersion[];
  writerModel: string | null;
  storageOutcome: string | null;
  rejectionReason: string | null;
  /** null = retrieval was never recorded; [] = recorded, and never retrieved. */
  retrievals: { traceId: string; at: string | null; rank: number | null; score: number | null }[] | null;
  /** The engine's own fields exactly as supplied. */
  nativeMetadata: Record<string, unknown> | null;
  provenance: Provenance;
}

// ---------------------------------------------------------------- conversations and traces

export interface Message {
  id: string;
  conversationId: string;
  role: "user" | "assistant" | "system";
  content: string;
  /** Seconds from the start of the case, when only relative time exists. */
  offsetSeconds: number | null;
  at: string | null;
  language: Language | null;
}

export type MemoryChangeAction = "add" | "update" | "supersede" | "delete" | "reject" | "conflict" | "no_change";

export interface MemoryChange {
  messageId: string;
  action: MemoryChangeAction;
  memoryId: string | null;
  text: string;
  reason: string | null;
}

/** Everything recorded for one message. A missing part is null, and the screen says it cannot be rebuilt. */
export interface MessageTrace {
  traceId: string;
  messageId: string;
  engine: Engine;
  configurationVersion: string | null;
  stages: StageEvent[];
  changes: MemoryChange[] | null;
  /** Active memory ids before and after this message. null = no snapshot was recorded. */
  memoryBefore: string[] | null;
  memoryAfter: string[] | null;
  retrieved: { memoryId: string; rank: number | null; score: number | null }[] | null;
}

// ---------------------------------------------------------------- failure attribution

export type Confidence = "confirmed" | "suspected" | "insufficient_evidence";

export interface Attribution {
  /** First stage with recorded evidence of failure. null = the evidence does not name one. */
  stage: StageId | null;
  /** When only a range is known, e.g. "after the writer, before the final memory". */
  between: [StageId, StageId] | null;
  confidence: Confidence;
  explanation: string;
  evidence: string[];
  /** Later stages that went wrong because of it. Never counted as separate causes. */
  downstream: StageId[];
}

// ---------------------------------------------------------------- evaluations

export type Grade = "passed" | "failed" | "partial" | "not_evaluated";
export type Severity = "critical" | "high" | "medium" | "low";

export interface ExpectedMemory {
  text: string;
  category: MemoryCategory | null;
  certainty: string | null;
  evidenceMessageIds: string[];
  operation: string | null;
}

export interface Problem {
  kind: string;
  text: string;
  severity: Severity;
}

/** A human's or helper model's grade recorded in the file. Kept beside the automatic grade, never over it. */
export interface Adjudication {
  grader: string;
  grade: Grade;
  reasoning: string | null;
}

export interface EvalCase {
  id: string;
  runId: string;
  scope: TenantScope;
  chatSource: ChatSource | null;
  language: Language;
  engine: Engine;
  title: string;
  messages: Message[] | null;
  traces: MessageTrace[] | null;
  memories: MemoryRecord[] | null;
  expected: ExpectedMemory[] | null;
  forbidden: string[] | null;
  problems: Problem[];
  /** Memory checks in this case. null = not scored. */
  correct: number | null;
  expectedCount: number | null;
  grade: Grade;
  criteria: string | null;
  expectedReply: string | null;
  draftReply: string | null;
  finalReply: string | null;
  /** Stages known for the case as a whole, when the source has no per-message record. */
  caseStages: StageEvent[];
  attribution: Attribution | null;
  adjudications: Adjudication[];
  categories: Partial<Record<MemoryCategory, { correct: number; expected: number }>>;
  usage: { calls: number | null; tokens: Tokens; costInr: number | null; latencyMs: number | null };
  replyChecks: {
    /** true = the rule was broken, false = checked and clean, null = not checked. */
    unsafe: boolean | null;
    promptLeak: boolean | null;
    usedMemory: boolean | null;
    fluency: number | null;
    naturalness: number | null;
    persona: boolean | null;
  };
}

export interface EvalRun {
  id: string;
  name: string;
  description: string;
  dataset: string;
  /** Fingerprint of the questions. Equal fingerprints = the same conversations. */
  datasetFingerprint: string | null;
  /** Scorer used. Two runs compare only when both this and the fingerprint match. */
  scoring: string;
  format: string;
  provenance: Provenance;
  engine: Engine;
  writerModel: string | null;
  replyModel: string | null;
  configuration: Record<string, string>;
  /** Order within one dataset's history; null when the source gives none. */
  sequence: number | null;
  startedAt: string | null;
  status: "completed" | "blocked" | "partial";
  statusReason: string | null;
  source: SourceFile;
  tenantIds: string[];
}

export interface SourceFile {
  path: string;
  sha256: string | null;
  kind: "historical_artifact" | "synthetic_fixture" | "local_import";
}

// ---------------------------------------------------------------- cost

export type ReservationState = "reserved" | "settled" | "released_unbilled" | "unresolved" | "overrun";

export interface SpendOperation {
  id: string;
  operationId: string;
  scope: TenantScope;
  runId: string | null;
  caseId: string | null;
  engine: Engine;
  kind: "writer" | "reply" | "embedding";
  isRetry: boolean;
  modelId: string;
  provider: string;
  state: ReservationState;
  estimatedUsd: number | null;
  actualUsd: number | null;
  tokens: Tokens;
  latencyMs: number | null;
  errorCode: string | null;
  httpStatus: number | null;
  createdAt: string | null;
  updatedAt: string | null;
  provenance: Provenance;
}

export interface Budget {
  key: string;
  tenantId: string;
  capUsd: number;
  haltOnUnresolved: boolean;
  halted: boolean;
  haltReason: string | null;
  provenance: Provenance;
}

export interface ExchangeRate {
  usdToInr: number;
  source: string;
  verified: boolean;
}

// ---------------------------------------------------------------- registry

export interface ModelPricing {
  inputUsdPer1m: number | null;
  outputUsdPer1m: number | null;
  source: string;
  verified: boolean;
}

export interface RegistryModel {
  id: string;
  label: string;
  provider: string;
  role: "writer" | "reply";
  serviceTier: string | null;
  structuredOutput: string;
  pricing: ModelPricing;
  enabled: boolean;
  evaluationStatus: string;
  productionReady: boolean;
}

export interface RegistrySnapshot {
  writers: RegistryModel[];
  replyModels: RegistryModel[];
  embedding: { id: string; dims: number };
  exchangeRate: ExchangeRate;
  pricingVersion: string;
  sources: SourceFile[];
}

// ---------------------------------------------------------------- health

export interface Incident {
  id: string;
  scope: TenantScope;
  kind: string;
  severity: Severity;
  title: string;
  detail: string;
  at: string | null;
  runId: string | null;
  caseId: string | null;
  operationId: string | null;
  open: boolean;
  /** Saved reports use historical. The separate events reader uses IntegrationEvent. */
  feed: "historical" | "live";
  provenance: Provenance;
}

// ---------------------------------------------------------------- what a page receives

/** One tenant's slice. Built on the server; a page never receives another tenant's records. */
export interface LabData {
  contractVersion: typeof CONTRACT_VERSION;
  tenant: Tenant;
  tenants: Pick<Tenant, "id" | "name" | "isClient">[];
  runs: EvalRun[];
  cases: EvalCase[];
  operations: SpendOperation[];
  budgets: Budget[];
  incidents: Incident[];
  registry: RegistrySnapshot;
  notices: string[];
}

export const ANSWER_VERDICTS = ["correct", "incorrect", "inconclusive"] as const;
export type AnswerVerdict = (typeof ANSWER_VERDICTS)[number];

export interface IntegrationEvent {
  contractVersion: typeof CONTRACT_VERSION;
  eventId: string;
  tenantId: string;
  engine: Exclude<Engine, "legacy">;
  stage: StageId;
  outcome: Exclude<StageStatus, "not_instrumented" | "not_applicable">;
  /** Only final_reply events can carry a reply evaluation. */
  verdict?: AnswerVerdict;
  at: string;
  /** Required: the backend always knows it. An "owner-test:" person is the playground, anyone else the connected API. */
  chatSource: Exclude<ChatSource, "test_set">;
  /** Required for grouping stages from the same turn. */
  traceId: string;
  agentId?: string;
  conversationId?: string;
  messageId?: string;
  configurationVersion?: "unified" | "card_v2";
  memoryId?: string;
  modelId?: string;
  tokens?: Tokens;
  billingOperationId?: string;
  latencyMs?: number;
  error?: { code: string; message: string };
}
