import { apiFetch } from "@/lib/api";
import { operatorFetch } from "@/lib/operator";

/**
 * Release B Agent & Memory Configuration API types, pure helpers, and client methods.
 *
 * Mirrors backend/app/companion/config_catalog.py and backend/app/companion/agent_config.py.
 * Commercial billing, subscriptions, wallets, invoices, and markups belong to Release C
 * and are intentionally excluded here.
 */

export type PresetId =
  | "economy"
  | "balanced"
  | "companion"
  | "tamil_specialist"
  | "claude"
  | "premium"
  | "experimental"
  | "custom";

export type EngineId = "mem0_oss" | "ninai" | "card" | "card_v2";
export type NewAgentEngineId = "mem0_oss";
export type RouteId =
  | "openrouter"
  | "openrouter_standard"
  | "google_byok"
  | "anthropic_byok"
  | "direct_google"
  | "direct_anthropic";
export type FundingSourceId = "anril_managed" | "customer_byok";
export type VerificationStatus = "unverified" | "offline_verified" | "staging_verified" | "blocked";
export type EvaluationStatus = "not_evaluated" | "partial_exam" | "evaluated" | "failed";
export type ModelProvider =
  | "deepseek"
  | "openai"
  | "google"
  | "anthropic"
  | "meta"
  | "qwen"
  | "thinkingmachines";
export type LifecycleStatus = "active" | "preview" | "deprecated" | "disabled";
export type WriterMode = "single" | "specialised";
export type ExtractionTimingMode = "per_exchange" | "batch" | "hybrid_batch";
export type ExtractionMode = "guided" | "manual";
export type ExtractionDetailLevel = "concise" | "balanced" | "detailed";
export type MemoryCategory = "semantic" | "episodic" | "procedural";
export type CredentialStatus = "active" | "revoked" | "disabled";
export type EffectiveMode = "release_b" | "legacy_pinned" | "configuration_required";

export const UNITS_PER_USD = 1_000_000_000_000; // picodollars — mirrors backend UNITS_PER_USD
export const FIXED_EMBEDDING_MODEL = "gemini-embedding-2";
export const FIXED_EMBEDDING_DIMS = 768;
export const FIXED_EMBEDDING_DEFAULT_ROUTE = "direct_google";
export const MEMORY_CATEGORIES: readonly MemoryCategory[] = ["semantic", "episodic", "procedural"];
export const REJECTED_ENGINE_TOKENS: readonly string[] = ["mem0"];

export const MAX_EXTRACTION_RULES = 20;
export const MAX_EXTRACTION_RULE_CHARS = 200;
export const MAX_EXTRACTION_EXAMPLES = 10;
export const MAX_EXAMPLE_INPUT_CHARS = 1000;
export const MAX_EXAMPLE_CLAUSE_CHARS = 500;
export const MAX_EXTRACTION_INSTRUCTION_CHARS = 2000;
export const MAX_MANUAL_EXTRACTION_CHARS = 4000;

export interface ExtractionExample {
  input: string;
  remember: string;
  ignore: string;
}

export interface MemoryExtractionConfig {
  mode: ExtractionMode;
  customer_instructions: string;
  assistant_instructions: string;
  remember_rules: string[];
  ignore_rules: string[];
  languages: string[];
  preserve_original_language: boolean;
  detail_level: ExtractionDetailLevel;
  examples: ExtractionExample[];
  manual_instructions: string;
}

export interface ExtractionPreviewResponse {
  effective_instructions: string;
  char_count: number;
  warnings: string[];
}

export interface MemoryCategoriesConfig {
  enabled: boolean;
  auto_classify: boolean;
  custom_categories: string[];
  allowed_categories: string[];
}

export interface RetrievalConfig {
  hybrid_enabled: boolean;
  hybrid_semantic_weight: number;
  rerank_enabled: boolean;
  cross_language_enabled: boolean;
  min_relevance: number;
  max_results: number;
  latest_valid_only: boolean;
}

export interface MemoryDecayConfig {
  enabled: boolean;
  half_life_days: number;
  recency_boost: number;
  frequency_boost: number;
  permanent_categories: string[];
  min_decay_floor: number;
}

export const DEFAULT_MEMORY_CATEGORIES: MemoryCategoriesConfig = {
  enabled: false,
  auto_classify: true,
  custom_categories: [],
  allowed_categories: [],
};

export const DEFAULT_RETRIEVAL_CONFIG: RetrievalConfig = {
  hybrid_enabled: false,
  hybrid_semantic_weight: 0.7,
  rerank_enabled: false,
  cross_language_enabled: false,
  min_relevance: 0.0,
  max_results: 8,
  latest_valid_only: false,
};

export const DEFAULT_MEMORY_DECAY: MemoryDecayConfig = {
  enabled: false,
  half_life_days: 90,
  recency_boost: 0.15,
  frequency_boost: 0.1,
  permanent_categories: ["personal", "family", "boundaries", "health"],
  min_decay_floor: 0.25,
};

export function normalizeMemoryCategories(
  value: Partial<MemoryCategoriesConfig> | null | undefined,
): MemoryCategoriesConfig {
  return {
    enabled: typeof value?.enabled === "boolean" ? value.enabled : false,
    auto_classify: typeof value?.auto_classify === "boolean" ? value.auto_classify : true,
    custom_categories: Array.isArray(value?.custom_categories) ? [...value.custom_categories] : [],
    allowed_categories: Array.isArray(value?.allowed_categories) ? [...value.allowed_categories] : [],
  };
}

export function normalizeRetrievalConfig(
  value: Partial<RetrievalConfig> | null | undefined,
): RetrievalConfig {
  const num = (v: unknown, fallback: number) => (typeof v === "number" && Number.isFinite(v) ? v : fallback);
  return {
    hybrid_enabled: typeof value?.hybrid_enabled === "boolean" ? value.hybrid_enabled : false,
    hybrid_semantic_weight: num(value?.hybrid_semantic_weight, 0.7),
    rerank_enabled: typeof value?.rerank_enabled === "boolean" ? value.rerank_enabled : false,
    cross_language_enabled: typeof value?.cross_language_enabled === "boolean" ? value.cross_language_enabled : false,
    min_relevance: num(value?.min_relevance, 0.0),
    max_results: Math.round(num(value?.max_results, 8)),
    latest_valid_only: typeof value?.latest_valid_only === "boolean" ? value.latest_valid_only : false,
  };
}

export function normalizeMemoryDecay(
  value: Partial<MemoryDecayConfig> | null | undefined,
): MemoryDecayConfig {
  const num = (v: unknown, fallback: number) => (typeof v === "number" && Number.isFinite(v) ? v : fallback);
  return {
    enabled: typeof value?.enabled === "boolean" ? value.enabled : false,
    half_life_days: num(value?.half_life_days, 90),
    recency_boost: num(value?.recency_boost, 0.15),
    frequency_boost: num(value?.frequency_boost, 0.1),
    permanent_categories: Array.isArray(value?.permanent_categories)
      ? [...value.permanent_categories]
      : [...DEFAULT_MEMORY_DECAY.permanent_categories],
    min_decay_floor: num(value?.min_decay_floor, 0.25),
  };
}

export const DEFAULT_MEMORY_EXTRACTION: MemoryExtractionConfig = {
  mode: "guided",
  customer_instructions: "",
  assistant_instructions: "",
  remember_rules: [],
  ignore_rules: [],
  languages: [],
  preserve_original_language: true,
  detail_level: "balanced",
  examples: [],
  manual_instructions: "",
};

export function normalizeMemoryExtraction(
  value: Partial<MemoryExtractionConfig> | null | undefined,
): MemoryExtractionConfig {
  if (!value) {
    return {
      ...DEFAULT_MEMORY_EXTRACTION,
      remember_rules: [],
      ignore_rules: [],
      languages: [],
      examples: [],
    };
  }
  return {
    mode: value.mode === "manual" ? "manual" : "guided",
    customer_instructions: typeof value.customer_instructions === "string" ? value.customer_instructions : "",
    assistant_instructions: typeof value.assistant_instructions === "string" ? value.assistant_instructions : "",
    remember_rules: Array.isArray(value.remember_rules) ? [...value.remember_rules] : [],
    ignore_rules: Array.isArray(value.ignore_rules) ? [...value.ignore_rules] : [],
    languages: Array.isArray(value.languages) ? [...value.languages] : [],
    preserve_original_language:
      typeof value.preserve_original_language === "boolean" ? value.preserve_original_language : true,
    detail_level:
      value.detail_level === "concise" || value.detail_level === "detailed" ? value.detail_level : "balanced",
    examples: Array.isArray(value.examples)
      ? value.examples.map((ex) => ({
          input: typeof ex?.input === "string" ? ex.input : "",
          remember: typeof ex?.remember === "string" ? ex.remember : "",
          ignore: typeof ex?.ignore === "string" ? ex.ignore : "",
        }))
      : [],
    manual_instructions: typeof value.manual_instructions === "string" ? value.manual_instructions : "",
  };
}

export function findExtractionValidationError(mc: MemoryExtractionConfig): string | null {
  if (mc.customer_instructions.length > MAX_EXTRACTION_INSTRUCTION_CHARS) {
    return `Customer instructions cannot exceed ${MAX_EXTRACTION_INSTRUCTION_CHARS} characters.`;
  }
  if (mc.assistant_instructions.length > MAX_EXTRACTION_INSTRUCTION_CHARS) {
    return `Assistant instructions cannot exceed ${MAX_EXTRACTION_INSTRUCTION_CHARS} characters.`;
  }
  if (mc.manual_instructions.length > MAX_MANUAL_EXTRACTION_CHARS) {
    return `Manual instructions cannot exceed ${MAX_MANUAL_EXTRACTION_CHARS} characters.`;
  }
  if (mc.remember_rules.length > MAX_EXTRACTION_RULES || mc.ignore_rules.length > MAX_EXTRACTION_RULES) {
    return `Each rule list can have at most ${MAX_EXTRACTION_RULES} items.`;
  }
  for (const item of [...mc.remember_rules, ...mc.ignore_rules]) {
    if (!item.trim()) return "Rule items cannot be blank.";
    if (item.length > MAX_EXTRACTION_RULE_CHARS) {
      return `Rule items cannot exceed ${MAX_EXTRACTION_RULE_CHARS} characters.`;
    }
  }
  if (mc.examples.length > MAX_EXTRACTION_EXAMPLES) {
    return `You can add at most ${MAX_EXTRACTION_EXAMPLES} extraction examples.`;
  }
  for (let i = 0; i < mc.examples.length; i += 1) {
    const ex = mc.examples[i];
    if (!ex.input.trim()) {
      return `Example ${i + 1} needs a sample message before saving or previewing.`;
    }
    if (ex.input.length > MAX_EXAMPLE_INPUT_CHARS) {
      return `Example ${i + 1} input cannot exceed ${MAX_EXAMPLE_INPUT_CHARS} characters.`;
    }
    if (!ex.remember.trim() && !ex.ignore.trim()) {
      return `Example ${i + 1} must include what to remember or what to ignore.`;
    }
    if (ex.remember.length > MAX_EXAMPLE_CLAUSE_CHARS || ex.ignore.length > MAX_EXAMPLE_CLAUSE_CHARS) {
      return `Example ${i + 1} remember/ignore notes cannot exceed ${MAX_EXAMPLE_CLAUSE_CHARS} characters.`;
    }
  }
  return null;
}

/**
 * The only engines a new agent (or a client policy, or a migration target) may use. Applied whatever the server
 * catalogue or a stored policy says. Ninai and Card V2 stay readable on historical records only.
 */
export const NEW_AGENT_ENGINES: readonly NewAgentEngineId[] = ["mem0_oss"];
export const MIGRATION_TARGET_OPTIONS: { value: NewAgentEngineId; label: string }[] = [
  { value: "mem0_oss", label: "Mem0 Native" },
];
/** Names for retired engines, which the server catalogue no longer lists but saved agents may still carry. */
const RETIRED_ENGINE_LABEL: Partial<Record<EngineId, string>> = { ninai: "Ninai Unified", card_v2: "Card V2 (legacy)" };

export function isNewAgentEngine(id: string | null | undefined): id is NewAgentEngineId {
  return NEW_AGENT_ENGINES.some((e) => e === id);
}

export function newAgentEngines(catalog: CatalogPayload): EngineCatalogItem[] {
  return catalog.engines.filter((e) => e.new_agent_allowed && isNewAgentEngine(e.id));
}

/** Presets that do not force a retired engine (this drops "experimental", which ran on Ninai). */
export function newAgentPresets(catalog: CatalogPayload): PresetEntry[] {
  return catalog.presets.filter((p) => p.id !== "experimental" && (p.engine === null || isNewAgentEngine(p.engine)));
}

/** Drops retired engines and their preset from a policy, so a stored one is never written back. */
export function withoutRetiredEngines<T extends { allowed_engines: string[]; allowed_presets: PresetId[] }>(
  policy: T,
): T & { allowed_engines: NewAgentEngineId[] } {
  return {
    ...policy,
    // Never silently grant an engine an admin did not choose when a policy only listed retired engines.
    allowed_engines: policy.allowed_engines.filter(isNewAgentEngine),
    allowed_presets: policy.allowed_presets.filter((id) => id !== "experimental"),
  };
}

function assertMem0Only(input: { engine?: string | null; preset_id?: string | null }): void {
  if ((input.engine && !isNewAgentEngine(input.engine)) || input.preset_id === "experimental") {
    throw new Error("Only Mem0 Native can be selected for an agent.");
  }
}

export const CATALOG_VERSION = "2026-12-25.v1";
export const PRESET_VERSION = "2026-12-25.v1";

export interface ModelEntry {
  key: string;
  model_id: string;
  display_name: string;
  provider: ModelProvider;
  can_reply: boolean;
  can_write: boolean;
  default_route: RouteId;
  allowed_routes: RouteId[];
  service_tier?: string | null;
  supports_tools?: boolean | null;
  supports_structured_output?: boolean | null;
  supports_streaming?: boolean | null;
  route_verified?: boolean;
  verification_status: VerificationStatus;
  evaluation_status: EvaluationStatus;
  lifecycle_status: LifecycleStatus;
  credential_available?: boolean;
  notes?: string;
}

export interface PresetEntry {
  id: PresetId;
  label: string;
  version: string;
  writer_model_id: string | null;
  reply_model_id: string | null;
  engine: EngineId | null;
  target_language?: string | null;
  target_style?: string;
  description?: string;
  constraints?: string[];
}

export interface EngineCatalogItem {
  id: EngineId;
  label: string;
  new_agent_allowed: boolean;
}

export interface EmbeddingTarget {
  model_id: string;
  dimensions: number;
  default_route: RouteId;
  allowed_routes: RouteId[];
  verified: boolean;
  notes: string;
}

export interface CustomerPermissions {
  allow_advanced_timing: boolean;
  allow_specialised_writers: boolean;
  allow_small_talk: boolean;
  allow_fallbacks: boolean;
  allow_sharing: boolean;
  allow_retention_edit: boolean;
  max_retention_memory_days: number | null;
  max_retention_chat_days: number | null;
  allowed_reply_models?: string[];
  allowed_writer_models?: string[];
}

export interface CatalogPayload {
  catalog_version: string;
  preset_version: string;
  /** Preset to suggest (never apply) per language code. */
  suggested_presets?: Record<string, PresetId>;
  engines: EngineCatalogItem[];
  embedding: EmbeddingTarget;
  models: ModelEntry[];
  presets: PresetEntry[];
  /** Returned by GET /api/v1/companions/config/catalog (customer view). */
  policy_configured?: boolean;
  release_b_rollout_enabled?: boolean;
  /** Returned by GET /api/v1/companions/config/catalog when policy_configured is true. */
  permissions?: CustomerPermissions;
  /** Optional per-role allowlists when the backend exposes them separately from `models`. */
  allowed_reply_models?: string[];
  allowed_writer_models?: string[];
  /** Optional admin credential availability per model provider or route (never raw keys). */
  provider_credentials?: Partial<Record<ModelProvider, boolean>>;
  route_credentials?: Partial<Record<RouteId, boolean>>;
  provider_routes?: Record<string, RouteId>;
}

export interface ExtractionTiming {
  mode: ExtractionTimingMode;
  batch_size: number | null;
  inactivity_seconds: number | null;
  max_delay_seconds: number | null;
}

/** Public masked credential reference metadata. NEVER carries raw API keys or secret_ref. */
export interface CredentialRefPublic {
  id: string;
  tenant_id: string;
  owner_type: FundingSourceId;
  provider: "openrouter" | "google" | "anthropic";
  route_id: RouteId;
  masked_tail: string;
  workspace_tag: string | null;
  isolation_verified: boolean;
  status: CredentialStatus;
  created_at: string;
  revoked_at: string | null;
}

/** Payload for registering a vault reference in the Operator Console. Never accepts raw keys. */
export interface CredentialRefInput {
  owner_type: FundingSourceId;
  provider: "openrouter" | "google" | "anthropic";
  route_id: RouteId;
  secret_ref: string;
  masked_tail: string;
  workspace_tag?: string | null;
  isolation_verified: boolean;
}

export const ROLLOUT_COPY = {
  label: "Start new agents on Mem0",
  helper: "When on, agents this client creates from now on use the Mem0 memory engine. Existing agents do not change.",
} as const;

export interface ClientPolicy {
  tenant_id: string;
  policy_version: number;
  allowed_reply_models: string[];
  allowed_writer_models: string[];
  /** As stored by the server: an old policy may still list a retired engine. */
  allowed_engines: EngineId[];
  allowed_presets: PresetId[];
  allow_advanced_timing: boolean;
  allow_specialised_writers: boolean;
  allow_small_talk: boolean;
  allow_fallbacks: boolean;
  allow_sharing: boolean;
  allow_retention_edit: boolean;
  allow_unverified_models: boolean;
  /** New agents of this client start on Mem0. Omitted on save = the server keeps the saved value. */
  release_b_rollout_enabled?: boolean;
  settings_enabled?: boolean;
  runtime_enabled?: boolean;
  provider_routes: Record<string, RouteId>;
  default_funding_source: FundingSourceId;
  credit_fallback_enabled: boolean;
  credit_fallback_sources: FundingSourceId[];
  daily_limit_usd_pico: number | null;
  monthly_limit_usd_pico: number | null;
  emergency_allowance_usd_pico: number;
  budget_timezone: string;
  alert_thresholds_pct: number[];
  alert_channels: string[];
  max_retention_memory_days: number | null;
  max_retention_chat_days: number | null;
  /** Returned by GET /api/v1/operator/clients/{tenant_id}/ai-policy; false when no policy row exists yet. */
  configured?: boolean;
  updated_by?: string;
  updated_at?: string;
}

export type ClientPolicyUpdateInput = Omit<ClientPolicy, "tenant_id" | "policy_version" | "updated_by" | "updated_at" | "allowed_engines"> & {
  allowed_engines: NewAgentEngineId[];
  expected_version: number;
};

/** Subset of tenant policy safe to expose to customer Agent Settings UI. */
export interface CustomerAllowedPolicy {
  allowed_reply_models: string[];
  allowed_writer_models: string[];
  allowed_engines: EngineId[];
  allowed_presets: PresetId[];
  allow_advanced_timing: boolean;
  allow_specialised_writers: boolean;
  allow_small_talk: boolean;
  allow_fallbacks: boolean;
  allow_sharing: boolean;
  allow_retention_edit: boolean;
  allow_unverified_models: boolean;
  max_retention_memory_days: number | null;
  max_retention_chat_days: number | null;
}

export interface AgentConfig {
  tenant_id: string;
  agent_id: string;
  config_version: number;
  preset_id: PresetId;
  preset_version: string;
  memory_enabled: boolean;
  engine: EngineId;
  reply_model_id: string;
  writer_mode: WriterMode;
  writer_model_id: string | null;
  specialised_writers: Record<MemoryCategory, string> | null;
  embedding_model_id: string;
  embedding_dims: number;
  extraction_timing: ExtractionTiming;
  language: string;
  small_talk_enabled: boolean;
  small_talk_model_id: string | null;
  reply_fallback_chain: string[];
  writer_fallback_chain: string[];
  retention_memory_days: number | null;
  retention_chat_days: number | null;
  memory_expiration_date?: string | null;
  sharing_enabled: boolean;
  weekly_tidy_enabled?: boolean;
  memory_extraction?: MemoryExtractionConfig;
  memory_categories?: MemoryCategoriesConfig;
  retrieval_config?: RetrievalConfig;
  memory_decay?: MemoryDecayConfig;
  updated_by?: string;
  updated_at?: string;
}

export type AgentConfigPatchInput = Partial<
  Omit<AgentConfig, "tenant_id" | "agent_id" | "config_version" | "embedding_model_id" | "embedding_dims" | "updated_by" | "updated_at">
>;

export interface EffectiveConfig {
  tenant_id: string;
  agent_id: string;
  mode: EffectiveMode;
  config_version: number;
  policy_version: number;
  engine: string;
  memory_enabled: boolean;
  preset_id: string | null;
  preset_version: string | null;
  reply_model_id: string | null;
  reply_route: string | null;
  reply_funding_source: string | null;
  writer_mode: string;
  writer_model_id: string | null;
  specialised_writers: Record<MemoryCategory, string> | null;
  writer_routes: Record<string, string>;
  writer_funding_source: string | null;
  embedding_model_id: string | null;
  embedding_dims: number | null;
  embedding_route: string | null;
  embedding_funding_source: string | null;
  extraction_timing: ExtractionTiming | { mode: "legacy" };
  language: string;
  small_talk_enabled: boolean;
  small_talk_model_id: string | null;
  reply_fallback_chain: string[];
  writer_fallback_chain: string[];
  retention_memory_days: number | null;
  retention_chat_days: number | null;
  memory_expiration_date?: string | null;
  sharing_enabled: boolean;
  weekly_tidy_enabled?: boolean;
  memory_extraction?: MemoryExtractionConfig;
  memory_categories?: MemoryCategoriesConfig;
  retrieval_config?: RetrievalConfig;
  memory_decay?: MemoryDecayConfig;
  budget_eligible: boolean;
  dispatch_allowed: boolean;
  unavailable_reasons: string[];
}

export interface AssistUsage {
  input_tokens: number | null;
  output_tokens: number | null;
  cost_usd: number | null;
  latency_ms: number | null;
}

export interface AssistInstructionsResponse {
  suggestion: MemoryExtractionConfig;
  model_used: string;
  usage: AssistUsage;
  applied: false;
  note: string;
}

export interface SuggestedCategory {
  name: string;
  reason: string;
}

export interface AssistCategoriesResponse {
  categories: SuggestedCategory[];
  model_used: string;
  usage: AssistUsage;
  applied: false;
  note: string;
}

export interface ModelComparisonRow {
  model_id: string;
  display_name: string;
  provider: string;
  can_reply: boolean;
  can_write: boolean;
  service_tier: string | null;
  supports_tools: boolean | null;
  supports_structured_output: boolean | null;
  supports_streaming: boolean | null;
  pricing: {
    input_usd_per_1m: number;
    output_usd_per_1m: number;
    source: "catalogue_reference" | "catalogue_estimate";
  } | null;
  measured_median_latency_ms: number | null;
  measured_p95_latency_ms: number | null;
  measured_error_rate: number | null;
  measured_accuracy: number | null;
  sample_count: number;
  evidence_source: string | null;
  notes: string;
}

export interface ModelComparisonResponse {
  models: ModelComparisonRow[];
  pricing_note: string;
  accuracy_note: string;
}

export interface AgentConfigBundle {
  config: AgentConfig | null;
  effective: EffectiveConfig;
  allowed?: CustomerAllowedPolicy;
  catalog?: CatalogPayload;
}

export interface StuckCharge {
  id: number;
  reason?: string;
  model?: string;
  amount_usd?: number | null;
  created_at?: string;
  [key: string]: unknown;
}

export interface ParkedTurn {
  seq: number;
  tenant: string;
  agent?: string;
  code?: string;
  updated?: string;
  [key: string]: unknown;
}

export interface StuckMemoryResponse {
  charges: StuckCharge[];
  turns: ParkedTurn[];
}

export interface MigrationConflict {
  code: string;
  summary: string;
  count?: number;
  severity: "warning" | "blocking";
}

export interface MigrationPreviewReport {
  migration_id?: string;
  agent_id: string;
  source_engine: EngineId;
  target_engine: NewAgentEngineId;
  target_namespace?: string;
  dry_run: boolean;
  generated_at?: string;
  eligible_count: number;
  excluded_count: number;
  conflict_count: number;
  expected_paid_ops: number;
  expected_paid_ops_note?: string;
  expected_paid_operations?: Record<string, number>;
  conflicts: MigrationConflict[];
  irrecoverable_differences: string[];
  can_proceed: boolean;
  blocked?: boolean;
  block_reasons?: string[];
  mutated?: boolean;
  retrieval_verified?: boolean;
}

/**
 * Response from GET /api/v1/companions/{agent_id}/config/migration/report.
 * When no migration has run or been recorded yet, backend returns `{ status: "none", agent_id }`.
 */
export interface MigrationStatusReport {
  status: string;
  agent_id: string;
  migration_id?: string;
  source_engine?: EngineId;
  target_engine?: NewAgentEngineId;
  target_namespace?: string;
  dry_run?: boolean;
  generated_at?: string;
  updated_at?: string;
  eligible_count?: number;
  excluded_count?: number;
  conflict_count?: number;
  expected_paid_ops?: number;
  expected_paid_ops_note?: string;
  expected_paid_operations?: Record<string, number>;
  conflicts?: MigrationConflict[];
  irrecoverable_differences?: string[];
  can_proceed?: boolean;
  blocked?: boolean;
  block_reasons?: string[];
  mutated?: boolean;
  retrieval_verified?: boolean;
  rollback_until?: string | null;
}

/** Mirrors backend/app/companion/migration/rollback.py RollbackPlan. */
export interface RollbackPlan {
  tenant_id: string;
  agent_id: string;
  from_engine: string;
  from_namespace: string;
  to_engine: string;
  to_namespace: string;
  can_rollback: boolean;
  block_reasons: string[];
  new_fact_ids: string[];
  corrected_ids: string[];
  erasure_ids: string[];
  resurrection_blocked_ids: string[];
  rollback_until: string | null;
  checked_at: string;
  mutated: boolean;
}

/** Mirrors backend/app/companion/migration/rollback.py RollbackResult. */
export interface RollbackResult {
  tenant_id: string;
  agent_id: string;
  rolled_back: boolean;
  from_engine: string;
  from_namespace: string;
  active_engine: string;
  active_namespace: string;
  fencing_epoch: number;
  preserved_new_fact_ids: string[];
  preserved_correction_ids: string[];
  preserved_erasure_ids: string[];
  resurrection_blocked_ids: string[];
}

export interface ConfigAuditEvent {
  id?: string | number;
  tenant_id?: string;
  agent_id?: string | null;
  action?: string;
  actor_id?: string;
  created_at?: string;
  [key: string]: unknown;
}

export interface ConfigAuditResponse {
  events: ConfigAuditEvent[];
}

/* ------------------------------------------------------------------ *
 * Secret protection & masking guards (matches backend agent_config.py)
 * ------------------------------------------------------------------ */

const SECRET_PATTERNS: RegExp[] = [
  /sk-[A-Za-z0-9_-]{8,}/,
  /AIza[A-Za-z0-9_-]{12,}/,
  /Bearer\s+[A-Za-z0-9._-]+/i,
];

const FORBIDDEN_CONFIG_KEYS = new Set([
  "api_key",
  "apikey",
  "secret",
  "token",
  "password",
  "authorization",
  "openrouter_api_key",
  "gemini_api_key",
  "anthropic_api_key",
  "openai_api_key",
  "raw_key",
  "plaintext_key",
  "private_key",
]);

/** Returns true if a string matches a plaintext API key or bearer token pattern. */
export function containsPlaintextSecret(value: string): boolean {
  if (!value) return false;
  return SECRET_PATTERNS.some((pat) => pat.test(value));
}

/**
 * Masks a key hint or value so only the last 4 non-whitespace characters are visible.
 * Never returns raw key text.
 */
export function maskSecretValue(raw: string): string {
  const cleaned = (raw || "").replace(/\s+/g, "");
  if (!cleaned) return "****";
  return cleaned.length >= 4 ? `...${cleaned.slice(-4)}` : "****";
}

/** Recursively verifies no secret-named keys or plaintext credential patterns appear. */
export function findSecretViolation(obj: unknown, path = ""): string | null {
  if (obj === null || obj === undefined) return null;
  if (typeof obj === "string") {
    if (containsPlaintextSecret(obj)) {
      return `Plaintext credential pattern detected at ${path || "input"}. Use a server vault reference instead.`;
    }
    return null;
  }
  if (Array.isArray(obj)) {
    for (let i = 0; i < obj.length; i += 1) {
      const hit = findSecretViolation(obj[i], `${path}[${i}]`);
      if (hit) return hit;
    }
    return null;
  }
  if (typeof obj === "object") {
    for (const [k, v] of Object.entries(obj as Record<string, unknown>)) {
      if (FORBIDDEN_CONFIG_KEYS.has(k.trim().toLowerCase())) {
        return `Secret field "${k}" is forbidden in configuration data.`;
      }
      const hit = findSecretViolation(v, path ? `${path}.${k}` : k);
      if (hit) return hit;
    }
  }
  return null;
}

/** Strips any unexpected secret fields before displaying credential metadata. */
export function toSafeCredentialDisplay(raw: Record<string, unknown>): CredentialRefPublic {
  const tail = typeof raw.masked_tail === "string" ? maskSecretValue(raw.masked_tail) : "****";
  return {
    id: String(raw.id ?? ""),
    tenant_id: String(raw.tenant_id ?? ""),
    owner_type: raw.owner_type === "customer_byok" ? "customer_byok" : "anril_managed",
    provider:
      raw.provider === "google" || raw.provider === "anthropic" ? raw.provider : "openrouter",
    route_id: (raw.route_id as RouteId) || "openrouter",
    masked_tail: tail,
    workspace_tag: typeof raw.workspace_tag === "string" ? raw.workspace_tag : null,
    isolation_verified: Boolean(raw.isolation_verified),
    status: raw.status === "revoked" || raw.status === "disabled" ? raw.status : "active",
    created_at: typeof raw.created_at === "string" ? raw.created_at : "",
    revoked_at: typeof raw.revoked_at === "string" ? raw.revoked_at : null,
  };
}

/* ------------------------------------------------------------------ *
 * Concurrency / HTTP 409 error helpers
 * ------------------------------------------------------------------ */

export interface ConflictInfo {
  isConflict: true;
  status: 409;
  message: string;
}

export function isConflictError(err: unknown): boolean {
  if (!err || typeof err !== "object") return false;
  const e = err as { status?: unknown; message?: unknown };
  if (e.status === 409) return true;
  if (typeof e.message === "string" && /stale\s+(config|policy)_version|409|conflict/i.test(e.message)) {
    return true;
  }
  return false;
}

export function parseConflictError(err: unknown, fallbackLabel = "settings"): ConflictInfo | null {
  if (!isConflictError(err)) return null;
  const rawMessage = err instanceof Error ? err.message : "";
  const message =
    rawMessage ||
    `These ${fallbackLabel} were updated in another tab or session. Reload the latest version before saving again.`;
  return { isConflict: true, status: 409, message };
}

/* ------------------------------------------------------------------ *
 * Pure config helpers (preset classification, filtering, diffs)
 * ------------------------------------------------------------------ */

/**
 * Mirrors backend config_catalog.classify_preset:
 * changing a preset-controlled model or engine automatically switches the label to "custom".
 */
export function classifyPreset(params: {
  preset_id: string | null | undefined;
  engine: string | null | undefined;
  writer_model_id: string | null | undefined;
  reply_model_id: string | null | undefined;
  catalog?: CatalogPayload;
}): PresetId {
  // Default to CATALOG_FIXTURE only for offline unit tests; runtime UI always passes live server catalog.
  const cat = params.catalog ?? CATALOG_FIXTURE;
  if (!params.preset_id) return "custom";
  const preset = cat.presets.find((p) => p.id === params.preset_id);
  if (!preset || preset.id === "custom") return "custom";
  if (preset.id === "experimental") {
    return params.engine === "ninai" ? "experimental" : "custom";
  }
  if (
    params.engine === preset.engine &&
    params.writer_model_id === preset.writer_model_id &&
    params.reply_model_id === preset.reply_model_id
  ) {
    return preset.id;
  }
  return "custom";
}

/** Applies a chosen preset to an AgentConfig draft without dropping invariants. */
export function applyPreset(
  current: AgentConfig,
  presetId: PresetId,
  catalog: CatalogPayload = CATALOG_FIXTURE,
): AgentConfig {
  const preset = catalog.presets.find((p) => p.id === presetId);
  if (!preset) return { ...current, preset_id: "custom" };
  const nextEngine = preset.engine ?? current.engine;
  const nextWriter = preset.writer_model_id ?? current.writer_model_id;
  const nextReply = preset.reply_model_id ?? current.reply_model_id;
  const resetSpecialised = Boolean(preset.writer_model_id);
  const nextTiming: ExtractionTiming =
    nextEngine !== current.engine
      ? {
          mode: nextEngine === "ninai" ? "hybrid_batch" : "per_exchange",
          batch_size: null,
          inactivity_seconds: null,
          max_delay_seconds: null,
        }
      : current.extraction_timing;
  const resolvedPreset = classifyPreset({
    preset_id: preset.id,
    engine: nextEngine,
    writer_model_id: nextWriter,
    reply_model_id: nextReply,
    catalog,
  });
  return {
    ...current,
    preset_id: resolvedPreset,
    preset_version: preset.version,
    engine: nextEngine,
    reply_model_id: nextReply,
    writer_mode: resetSpecialised ? "single" : current.writer_mode,
    writer_model_id: resetSpecialised ? nextWriter : current.writer_model_id,
    specialised_writers: resetSpecialised ? null : current.specialised_writers,
    extraction_timing: nextTiming,
    language: preset.target_language ?? current.language,
  };
}

export interface FilteredModelOption extends ModelEntry {
  deprecatedByPolicy: boolean;
  blocked: boolean;
  selectable: boolean;
  selectionBlockReason: string | null;
}

export interface FilteredEngineOption extends EngineCatalogItem {
  deprecatedByPolicy: boolean;
  /** False for a saved agent's retired engine: shown, never picked. */
  selectable: boolean;
}

export interface FilteredCatalogOptions {
  replyModels: FilteredModelOption[];
  writerModels: FilteredModelOption[];
  engines: FilteredEngineOption[];
  presets: PresetEntry[];
  restrictedFields: string[];
}

/**
 * Derives a CustomerAllowedPolicy from the live customer catalog response
 * (`GET /api/v1/companions/config/catalog`). Never invents extra permissions.
 */
export function deriveCustomerAllowedPolicy(
  catalog: CatalogPayload,
  _effective?: EffectiveConfig | null,
): CustomerAllowedPolicy {
  void _effective; // kept so callers need not change
  const unconfigured = catalog.policy_configured === false;
  const perms = catalog.permissions;
  const replyList = catalog.allowed_reply_models ?? perms?.allowed_reply_models;
  const writerList = catalog.allowed_writer_models ?? perms?.allowed_writer_models;
  const replySet = replyList ? new Set(replyList) : null;
  const writerSet = writerList ? new Set(writerList) : null;
  return {
    allowed_reply_models: unconfigured
      ? []
      : catalog.models
          .filter((m) => Boolean(m.can_reply) && (!replySet || replySet.has(m.model_id)))
          .map((m) => m.model_id),
    allowed_writer_models: unconfigured
      ? []
      : catalog.models
          .filter((m) => Boolean(m.can_write) && (!writerSet || writerSet.has(m.model_id)))
          .map((m) => m.model_id),
    allowed_engines: unconfigured
      ? []
      : newAgentEngines(catalog).map((e) => e.id as NewAgentEngineId),
    allowed_presets: unconfigured ? [] : newAgentPresets(catalog).map((p) => p.id),
    allow_advanced_timing: Boolean(perms?.allow_advanced_timing),
    allow_specialised_writers: Boolean(perms?.allow_specialised_writers),
    allow_small_talk: Boolean(perms?.allow_small_talk),
    allow_fallbacks: Boolean(perms?.allow_fallbacks),
    allow_sharing: Boolean(perms?.allow_sharing),
    allow_retention_edit: Boolean(perms?.allow_retention_edit),
    allow_unverified_models: false, // loads and saves only; affects nothing
    max_retention_memory_days: perms?.max_retention_memory_days ?? null,
    max_retention_chat_days: perms?.max_retention_chat_days ?? null,
  };
}

/**
 * Filters the server catalogue so customer UI shows ONLY authorised choices.
 * - `blocked` models are NEVER selectable.
 * - Currently saved values that were removed from policy stay visible and flagged
 *   so the UI never silently substitutes a different model or engine.
 */
export function filterCatalogForPolicy(
  catalog: CatalogPayload,
  policy: CustomerAllowedPolicy,
  current?: Pick<AgentConfig, "reply_model_id" | "writer_model_id" | "specialised_writers" | "engine" | "reply_fallback_chain" | "writer_fallback_chain">,
): FilteredCatalogOptions {
  const allowedReply = new Set(policy.allowed_reply_models);
  const allowedWriter = new Set(policy.allowed_writer_models);
  const allowedEngines = new Set<string>(policy.allowed_engines);
  const allowedPresets = new Set<string>(policy.allowed_presets);

  const currentReplyIds = new Set<string>();
  const currentWriterIds = new Set<string>();
  if (current) {
    currentReplyIds.add(current.reply_model_id);
    current.reply_fallback_chain.forEach((id) => currentReplyIds.add(id));
    if (current.writer_model_id) currentWriterIds.add(current.writer_model_id);
    if (current.specialised_writers) {
      Object.values(current.specialised_writers).forEach((id) => currentWriterIds.add(id));
    }
    current.writer_fallback_chain.forEach((id) => currentWriterIds.add(id));
  }

  const decorateModel = (m: ModelEntry, allowed: Set<string>): FilteredModelOption => {
    const deprecatedByPolicy = !allowed.has(m.model_id);
    const blocked = m.verification_status === "blocked";
    let selectionBlockReason: string | null = null;
    if (blocked) {
      selectionBlockReason = "Not available";
    } else if (deprecatedByPolicy) {
      selectionBlockReason = "Not currently permitted by policy";
    }
    return {
      ...m,
      deprecatedByPolicy,
      blocked,
      selectable: !blocked && !deprecatedByPolicy,
      selectionBlockReason,
    };
  };

  const replyModels: FilteredModelOption[] = catalog.models
    .filter((m) => m.can_reply && (allowedReply.has(m.model_id) || currentReplyIds.has(m.model_id)))
    .map((m) => decorateModel(m, allowedReply));

  const writerModels: FilteredModelOption[] = catalog.models
    // A saved writer that can no longer write stays visible, so it never looks swapped.
    .filter((m) => currentWriterIds.has(m.model_id) || (m.can_write && allowedWriter.has(m.model_id)))
    .map((m) => {
      const option = decorateModel(m, allowedWriter);
      return m.can_write ? option : { ...option, selectable: false, selectionBlockReason: "Can't write memories" };
    });

  const engines: FilteredEngineOption[] = newAgentEngines(catalog)
    .filter((e) => allowedEngines.has(e.id) || current?.engine === e.id)
    .map((e) => ({ ...e, deprecatedByPolicy: !allowedEngines.has(e.id), selectable: true }));
  if (current && !engines.some((e) => e.id === current.engine)) {
    const listed = catalog.engines.find((e) => e.id === current.engine);
    engines.push({
      id: current.engine,
      label: listed?.label ?? RETIRED_ENGINE_LABEL[current.engine] ?? current.engine,
      new_agent_allowed: false,
      deprecatedByPolicy: true,
      selectable: false,
    });
  }

  const presets: PresetEntry[] = newAgentPresets(catalog).filter(
    (p) => p.id === "custom" || allowedPresets.has(p.id),
  );

  const restrictedFields: string[] = [];
  if (!policy.allow_advanced_timing) restrictedFields.push("Extraction timing");
  if (!policy.allow_specialised_writers) restrictedFields.push("Specialised writers");
  if (!policy.allow_small_talk) restrictedFields.push("Small-talk routing");
  if (!policy.allow_fallbacks) restrictedFields.push("Fallback chains");
  if (!policy.allow_sharing) restrictedFields.push("Cross-agent memory sharing");
  if (!policy.allow_retention_edit) restrictedFields.push("Retention days");

  return { replyModels, writerModels, engines, presets, restrictedFields };
}

/* ------------------------------------------------------------------ *
 * Create form: nothing is pre-picked
 * ------------------------------------------------------------------ */

/** The preset to show as "Suggested" for a language, or null. It is never applied until clicked. */
export function suggestedPresetForLanguage(language: string, catalog: CatalogPayload): PresetId | null {
  const id = catalog.suggested_presets?.[language];
  return id && catalog.presets.some((p) => p.id === id) ? id : null;
}

export interface AgentPicks {
  memory_engine_id?: string | null;
  memory_writer_model_id?: string | null;
  reply_model_id?: string | null;
}

/** Whether Create may be on, and one line naming what is still missing. */
export function agentCreateReadiness(picks: AgentPicks): { canCreate: boolean; message: string | null } {
  const missing = [
    picks.memory_engine_id ? null : "a memory engine",
    picks.memory_writer_model_id ? null : "a memory writer",
    picks.reply_model_id ? null : "a reply model",
  ].filter((part): part is string => part !== null);
  if (!missing.length) return { canCreate: true, message: null };
  const last = missing.pop();
  const list = missing.length ? `${missing.join(", ")} and ${last}` : last;
  return { canCreate: false, message: `Choose ${list}.` };
}

export interface PickerOption {
  id: string;
  name: string;
  disabled: boolean;
  reason: string | null;
}

const NEEDS_KEY_REASON = "Ask Anril to turn this on";

/**
 * True when catalog credential availability marks a model/provider/route unavailable, OR when a saved
 * agent's `<reply|writer>:missing_credential:<route>:<funding>` reason covers this model.
 */
function lacksKey(model: ModelEntry, catalog: CatalogPayload, effective: EffectiveConfig | null | undefined): boolean {
  if (model.credential_available === false) return true;
  if (catalog.provider_credentials && catalog.provider_credentials[model.provider] === false) return true;
  if (catalog.route_credentials) {
    const configuredRoute = catalog.provider_routes?.[model.provider] ?? model.default_route;
    if (catalog.route_credentials[configuredRoute] === false) return true;
    if (
      model.allowed_routes.length > 0 &&
      model.allowed_routes.every((r) => catalog.route_credentials?.[r] === false)
    ) {
      return true;
    }
  }
  if (!effective) return false;
  const picked = [
    effective.reply_model_id,
    effective.writer_model_id,
    ...Object.values(effective.specialised_writers ?? {}),
  ];
  const providers = new Set(catalog.models.filter((m) => picked.includes(m.model_id)).map((m) => m.provider));
  return (effective.unavailable_reasons ?? []).some((reason) => {
    const [kind, code, route] = reason.split(":");
    if ((kind !== "reply" && kind !== "writer") || code !== "missing_credential") return false;
    if (!model.allowed_routes.includes(route as RouteId)) return false;
    return model.allowed_routes.length === 1 || providers.has(model.provider);
  });
}

/** Choices for the three pickers. Only what the client is allowed is listed; nothing is pre-selected. */
export function agentPickerOptions(
  catalog: CatalogPayload,
  context: { allowed?: CustomerAllowedPolicy | null; effective?: EffectiveConfig | null } = {},
): { engines: PickerOption[]; writers: PickerOption[]; replyModels: PickerOption[] } {
  if (catalog.policy_configured === false) return { engines: [], writers: [], replyModels: [] };
  const allowed = context.allowed ?? deriveCustomerAllowedPolicy(catalog);
  const models = (role: "reply" | "writer"): PickerOption[] => {
    const ids = new Set(role === "reply" ? allowed.allowed_reply_models : allowed.allowed_writer_models);
    return catalog.models
      .filter((m) => (role === "reply" ? m.can_reply : m.can_write) && ids.has(m.model_id))
      .map((m) => {
        const reason =
          m.verification_status === "blocked"
            ? "Not available"
            : lacksKey(m, catalog, context.effective) ? NEEDS_KEY_REASON : null;
        return { id: m.model_id, name: m.display_name, disabled: reason !== null, reason };
      });
  };
  const engines = newAgentEngines(catalog)
    .filter((e) => allowed.allowed_engines.includes(e.id))
    .map((e) => ({ id: e.id, name: e.label.replace("Mem0 OSS", "Mem0"), disabled: false, reason: null }));
  return { engines, writers: models("writer"), replyModels: models("reply") };
}

/** One plain sentence for a refused `POST /companions` (the `detail` of its 422). */
export function createRefusalMessage(detail: unknown): string {
  const fallback = "Could not create the agent. Try again.";
  if (typeof detail === "string") return detail || fallback;
  if (!detail || typeof detail !== "object") return fallback;
  const { code, message, allowed_writers } = detail as {
    code?: unknown;
    message?: unknown;
    allowed_writers?: { display_name: string }[];
  };
  if (code === "memory_engine_required") return "Choose a memory engine.";
  if (code === "reply_model_required") return "Choose a reply model.";
  if (code === "memory_writer_required") return "Choose a memory writer.";
  if (code === "memory_writer_not_allowed") {
    const names = (allowed_writers ?? []).map((w) => w.display_name).join(", ");
    return names
      ? `You can't use that memory writer. Pick one of these: ${names}.`
      : "You can't use that memory writer. Ask Anril to turn one on.";
  }
  return typeof message === "string" && message ? message : fallback;
}

export interface PrerequisiteNotice {
  code: string;
  severity: "warning" | "error";
  title: string;
  detail: string;
  fixHint: string;
  modelId?: string;
}

export interface PrerequisiteCheckContext {
  catalog?: CatalogPayload | null;
  config?: Pick<AgentConfig, "reply_model_id" | "writer_mode" | "writer_model_id" | "specialised_writers" | "small_talk_enabled" | "small_talk_model_id"> | null;
  allowedPolicy?: Pick<CustomerAllowedPolicy, "allow_unverified_models"> | null;
}

/**
 * Translates backend effective.unavailable_reasons into clear, honest prerequisite notices.
 * Also flags a selected blocked model.
 */
export function detectMissingPrerequisites(
  effective: EffectiveConfig | null | undefined,
  context?: PrerequisiteCheckContext,
): PrerequisiteNotice[] {
  if (!effective) return [];
  const notices: PrerequisiteNotice[] = [];
  const reportedBlockedModels = new Set<string>();

  const nameOf = (id: string | undefined, otherwise: string) =>
    context?.catalog?.models.find((m) => m.model_id === id)?.display_name ?? otherwise;
  const ASK = "Ask Anril to turn this on.";

  for (const reason of effective.unavailable_reasons ?? []) {
    const add = (
      severity: PrerequisiteNotice["severity"],
      title: string,
      detail: string,
      fixHint: string,
      modelId?: string,
    ) => notices.push({ code: reason, severity, title, detail, fixHint, ...(modelId ? { modelId } : {}) });
    const modelId = reason.split(":").slice(1).join(":") || undefined;

    if (reason === "client_policy_missing") {
      add("error", "Not set up yet", "No models are turned on for your business yet.", ASK);
    } else if (/^((reply|writer)_model_unverified|unverified_model)(:|$)/.test(reason)) {
      continue; // an old server reason: models are no longer gated on this
    } else if (reason === "writer_model_not_chosen") {
      add("error", "No memory writer chosen", "Pick a memory writer for this agent.", "Pick a writer and save.");
    } else if (reason.startsWith("writer_model_retired:")) {
      const name = nameOf(modelId, "The saved memory writer");
      add("error", "Memory writer unavailable",
        `${name} can't write memories for this agent right now. Pick another writer.`,
        "Pick another writer and save.", modelId);
    } else if (reason.startsWith("reply_model_blocked:") || reason.startsWith("writer_model_blocked:")) {
      const role = reason.startsWith("reply_") ? "reply model" : "memory writer";
      if (modelId) reportedBlockedModels.add(modelId);
      add("error", `This ${role} can't be used`,
        `${nameOf(modelId, `The saved ${role}`)} has been turned off.`, `Pick another ${role} and save.`, modelId);
      notices[notices.length - 1].code = "blocked_model";
    } else if (reason.startsWith("embedding:")) {
      add("error", "Memory is not turned on yet", "This agent can't save or look up memories right now.", ASK);
    } else if (reason.startsWith("reply:missing_credential:")) {
      add("error", "Reply model not turned on yet", "This agent can't send replies with the saved reply model yet.", ASK);
    } else if (reason.startsWith("writer:missing_credential:")) {
      add("warning", "Memory writer not turned on yet", "New memories are paused for this agent.", ASK);
    } else if (reason.startsWith("reply_model_not_allowed:")) {
      add("error", "Reply model is no longer available",
        `${nameOf(modelId, "The saved reply model")} is no longer turned on for your business.`,
        "Pick another reply model and save.");
    } else if (reason.startsWith("writer_model_not_allowed:")) {
      add("warning", "Memory writer is no longer available",
        `${nameOf(modelId, "The saved memory writer")} is no longer turned on for your business.`,
        "Pick another writer and save.");
    } else if (reason.startsWith("engine_not_allowed:")) {
      add("error", "Memory engine is no longer available",
        "The saved memory engine is no longer turned on for your business.", "Ask Anril to move this agent.");
    } else if (reason === "budget_limit_reached") {
      add("error", "Spending safety limit reached", "Your business has reached its daily or monthly spending limit.",
        "Ask Anril to check the limit.");
    } else {
      add("warning", "Something needs attention", "Part of this agent's setup is not working.", "Ask Anril to check it.");
    }
  }

  // Client-side defense-in-depth: never present a blocked model as usable.
  const catalog = context?.catalog;
  if (catalog) {
    const byId = new Map(catalog.models.map((m) => [m.model_id, m]));
    const selected: { role: string; modelId: string | null | undefined }[] = [
      { role: "reply", modelId: context?.config?.reply_model_id ?? effective.reply_model_id },
    ];
    const writerMode = context?.config?.writer_mode ?? effective.writer_mode;
    if (writerMode === "specialised") {
      const spec = context?.config?.specialised_writers ?? effective.specialised_writers;
      if (spec) {
        for (const [cat, mid] of Object.entries(spec)) {
          selected.push({ role: `${cat} writer`, modelId: mid });
        }
      }
    } else {
      selected.push({ role: "writer", modelId: context?.config?.writer_model_id ?? effective.writer_model_id });
    }
    if (context?.config?.small_talk_enabled ?? effective.small_talk_enabled) {
      selected.push({ role: "small-talk reply", modelId: context?.config?.small_talk_model_id ?? effective.small_talk_model_id });
    }

    for (const { role, modelId } of selected) {
      if (!modelId) continue;
      const entry = byId.get(modelId);
      if (!entry) continue;
      if (entry.verification_status === "blocked" && !reportedBlockedModels.has(modelId)) {
        reportedBlockedModels.add(modelId);
        notices.push({
          code: "blocked_model",
          severity: "error",
          title: `This ${role} model can't be used`,
          detail: `${entry.display_name} has been turned off.`,
          fixHint: `Pick another ${role} model and save.`,
          modelId,
        });
      }
    }
  }

  return notices;
}

export interface ConfigChangeDiffItem {
  field: string;
  label: string;
  from: string;
  to: string;
  impact: "low" | "medium" | "high";
  consequence: string;
}

function modelLabel(id: string | null | undefined, catalog: CatalogPayload): string {
  if (!id) return "None";
  return catalog.models.find((m) => m.model_id === id)?.display_name ?? "A model no longer listed";
}

function engineLabel(id: string | null | undefined, catalog: CatalogPayload): string {
  if (!id) return "None";
  return (catalog.engines.find((e) => e.id === id)?.label ?? "Another engine").replace("Mem0 OSS", "Mem0");
}

/**
 * Builds a plain-language preview of consequential changes before saving an AgentConfig.
 * Example: changing engine from mem0_oss -> ninai produces a "high" impact diff requiring migration.
 */
export function buildConsequentialChangeDiff(
  before: AgentConfig,
  after: AgentConfig,
  catalog: CatalogPayload = CATALOG_FIXTURE,
): ConfigChangeDiffItem[] {
  const diffs: ConfigChangeDiffItem[] = [];

  if (before.engine !== after.engine) {
    diffs.push({
      field: "engine",
      label: "Memory engine",
      from: engineLabel(before.engine, catalog),
      to: engineLabel(after.engine, catalog),
      impact: "high",
      consequence: "Saving can't move an agent to another engine. It needs a migration preview first.",
    });
  }
  if (before.memory_enabled !== after.memory_enabled) {
    diffs.push({
      field: "memory_enabled",
      label: "Long-term memory",
      from: before.memory_enabled ? "On" : "Off",
      to: after.memory_enabled ? "On" : "Off",
      impact: "high",
      consequence: after.memory_enabled
        ? "New conversations will save and use long-term facts."
        : "Memory writes stop immediately; existing stored memories remain untouched.",
    });
  }
  if (before.reply_model_id !== after.reply_model_id) {
    diffs.push({
      field: "reply_model_id",
      label: "Reply model",
      from: modelLabel(before.reply_model_id, catalog),
      to: modelLabel(after.reply_model_id, catalog),
      impact: "medium",
      consequence: "Future customer replies will use the new model. Tone, speed and cost may change.",
    });
  }
  if (before.writer_mode !== after.writer_mode) {
    diffs.push({
      field: "writer_mode",
      label: "Writer mode",
      from: before.writer_mode === "specialised" ? "Specialised (per category)" : "Single writer",
      to: after.writer_mode === "specialised" ? "Specialised (per category)" : "Single writer",
      impact: "medium",
      consequence: "Changes how semantic, episodic, and procedural memory entries are extracted.",
    });
  }
  if (before.writer_model_id !== after.writer_model_id && before.writer_mode === "single" && after.writer_mode === "single") {
    diffs.push({
      field: "writer_model_id",
      label: "Writer model",
      from: modelLabel(before.writer_model_id, catalog),
      to: modelLabel(after.writer_model_id, catalog),
      impact: "medium",
      consequence: "Affects how accurately future facts are extracted and updated.",
    });
  }
  if (JSON.stringify(before.specialised_writers) !== JSON.stringify(after.specialised_writers) && after.writer_mode === "specialised") {
    const fmt = (map: Record<MemoryCategory, string> | null) =>
      map ? MEMORY_CATEGORIES.map((c) => `${c}: ${modelLabel(map[c], catalog)}`).join(", ") : "None";
    diffs.push({
      field: "specialised_writers",
      label: "Specialised writers",
      from: fmt(before.specialised_writers),
      to: fmt(after.specialised_writers),
      impact: "medium",
      consequence: "Updates which writer model handles each Ninai memory category.",
    });
  }
  if (JSON.stringify(before.extraction_timing) !== JSON.stringify(after.extraction_timing)) {
    const fmtTiming = (t: ExtractionTiming) =>
      [t.mode, t.batch_size ? `batch=${t.batch_size}` : null, t.inactivity_seconds ? `idle=${t.inactivity_seconds}s` : null, t.max_delay_seconds ? `max=${t.max_delay_seconds}s` : null]
        .filter(Boolean)
        .join(" · ");
    diffs.push({
      field: "extraction_timing",
      label: "Extraction timing",
      from: fmtTiming(before.extraction_timing),
      to: fmtTiming(after.extraction_timing),
      impact: "medium",
      consequence: "Changes how soon new memories appear after a chat message.",
    });
  }
  if (before.small_talk_enabled !== after.small_talk_enabled || before.small_talk_model_id !== after.small_talk_model_id) {
    diffs.push({
      field: "small_talk",
      label: "Small-talk routing",
      from: before.small_talk_enabled ? `On (${modelLabel(before.small_talk_model_id, catalog)})` : "Off",
      to: after.small_talk_enabled ? `On (${modelLabel(after.small_talk_model_id, catalog)})` : "Off",
      impact: "medium",
      consequence: "Casual greetings bypass the primary reply model when enabled (no extra classifier call).",
    });
  }
  if (JSON.stringify(before.reply_fallback_chain) !== JSON.stringify(after.reply_fallback_chain)) {
    diffs.push({
      field: "reply_fallback_chain",
      label: "Reply fallback chain",
      from: before.reply_fallback_chain.length ? before.reply_fallback_chain.map((m) => modelLabel(m, catalog)).join(" → ") : "Off",
      to: after.reply_fallback_chain.length ? after.reply_fallback_chain.map((m) => modelLabel(m, catalog)).join(" → ") : "Off",
      impact: "medium",
      consequence: "When the primary reply model fails, requests try these models in order.",
    });
  }
  if (JSON.stringify(before.writer_fallback_chain) !== JSON.stringify(after.writer_fallback_chain)) {
    diffs.push({
      field: "writer_fallback_chain",
      label: "Writer fallback chain",
      from: before.writer_fallback_chain.length ? before.writer_fallback_chain.map((m) => modelLabel(m, catalog)).join(" → ") : "Off",
      to: after.writer_fallback_chain.length ? after.writer_fallback_chain.map((m) => modelLabel(m, catalog)).join(" → ") : "Off",
      impact: "medium",
      consequence: "When the primary writer model fails, extraction jobs try these models in order.",
    });
  }
  if (before.sharing_enabled !== after.sharing_enabled) {
    diffs.push({
      field: "sharing_enabled",
      label: "Cross-agent memory sharing",
      from: before.sharing_enabled ? "On" : "Off (isolated)",
      to: after.sharing_enabled ? "On" : "Off (isolated)",
      impact: "high",
      consequence: after.sharing_enabled
        ? "Memories become readable across permitted agents in this workspace."
        : "Memories are isolated strictly to this agent.",
    });
  }
  if (before.retention_memory_days !== after.retention_memory_days) {
    diffs.push({
      field: "retention_memory_days",
      label: "Memory retention",
      from: before.retention_memory_days ? `${before.retention_memory_days} days` : "Workspace default",
      to: after.retention_memory_days ? `${after.retention_memory_days} days` : "Workspace default",
      impact: "high",
      consequence: "Shorter retention windows permanently prune older stored memories.",
    });
  }
  if (before.retention_chat_days !== after.retention_chat_days) {
    diffs.push({
      field: "retention_chat_days",
      label: "Chat retention",
      from: before.retention_chat_days ? `${before.retention_chat_days} days` : "Workspace default",
      to: after.retention_chat_days ? `${after.retention_chat_days} days` : "Workspace default",
      impact: "high",
      consequence: "Shorter retention windows permanently prune older chat transcripts.",
    });
  }
  if ((before.memory_expiration_date ?? null) !== (after.memory_expiration_date ?? null)) {
    diffs.push({
      field: "memory_expiration_date",
      label: "Memory expiration date",
      from: before.memory_expiration_date || "No fixed date",
      to: after.memory_expiration_date || "No fixed date",
      impact: "high",
      consequence: "Applies an optional fixed expiration date to newly saved memories.",
    });
  }
  if (before.language !== after.language) {
    diffs.push({
      field: "language",
      label: "Language",
      from: before.language,
      to: after.language,
      impact: "low",
      consequence: "Updates the default reply language target for this agent.",
    });
  }
  if ((before.weekly_tidy_enabled ?? true) !== (after.weekly_tidy_enabled ?? true)) {
    const enabled = after.weekly_tidy_enabled ?? true;
    diffs.push({
      field: "weekly_tidy_enabled",
      label: "Weekly memory tidy-up",
      from: (before.weekly_tidy_enabled ?? true) ? "On" : "Off",
      to: enabled ? "On" : "Off",
      impact: "low",
      consequence: enabled
        ? "Memories are tidied once a week to merge duplicates and clear outdated facts."
        : "Weekly memory tidy-up pauses; existing memories stay untouched.",
    });
  }
  const beforeExtraction = normalizeMemoryExtraction(before.memory_extraction);
  const afterExtraction = normalizeMemoryExtraction(after.memory_extraction);
  if (JSON.stringify(beforeExtraction) !== JSON.stringify(afterExtraction)) {
    diffs.push({
      field: "memory_extraction",
      label: "Memory extraction instructions",
      from: beforeExtraction.mode === "manual" ? "Manual instructions" : "Guided rules",
      to: afterExtraction.mode === "manual" ? "Manual instructions" : "Guided rules",
      impact: "medium",
      consequence: "Future conversations use the updated rules when deciding what to remember.",
    });
  }
  if (before.preset_id !== after.preset_id && diffs.length === 0) {
    diffs.push({
      field: "preset_id",
      label: "Preset",
      from: before.preset_id,
      to: after.preset_id,
      impact: "low",
      consequence: "Updates the saved preset label.",
    });
  }

  return diffs;
}

/** True when an agent is pinned to its legacy configuration and must never auto-migrate. */
export function isLegacyPinned(effective: EffectiveConfig | null | undefined, config?: AgentConfig | null): boolean {
  if (effective) return effective.mode === "legacy_pinned";
  return !config;
}

export function picoToUsdString(pico: number | null | undefined): string {
  if (pico === null || pico === undefined) return "";
  // These are editable limits. Never round a stored budget just to render the form.
  const digits = String(pico).padStart(13, "0");
  const fraction = digits.slice(-12).replace(/0+$/, "");
  const whole = digits.slice(0, -12);
  return fraction ? `${whole}.${fraction.padEnd(2, "0")}` : whole;
}

export function usdStringToPico(input: string): number | null {
  const trimmed = input.trim();
  if (!trimmed) return null;
  const decimal = /^(\d+)(?:\.(\d{1,12}))?$/.exec(trimmed);
  if (decimal) return Number(decimal[1] + (decimal[2] ?? "").padEnd(12, "0"));
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed) || parsed < 0) return null;
  return Math.round(parsed * UNITS_PER_USD);
}

export function patchFromAgentConfig(original: AgentConfig, draft: AgentConfig): AgentConfigPatchInput {
  const patch: Record<string, unknown> = {};
  const keys: (keyof AgentConfigPatchInput)[] = [
    "preset_id",
    "preset_version",
    "memory_enabled",
    "engine",
    "reply_model_id",
    "writer_mode",
    "writer_model_id",
    "specialised_writers",
    "extraction_timing",
    "language",
    "small_talk_enabled",
    "small_talk_model_id",
    "reply_fallback_chain",
    "writer_fallback_chain",
    "retention_memory_days",
    "retention_chat_days",
    "memory_expiration_date",
    "sharing_enabled",
  ];
  for (const key of keys) {
    if (JSON.stringify(original[key]) !== JSON.stringify(draft[key])) {
      patch[key] = draft[key];
    }
  }
  if ((original.weekly_tidy_enabled ?? true) !== (draft.weekly_tidy_enabled ?? true)) {
    patch.weekly_tidy_enabled = draft.weekly_tidy_enabled ?? true;
  }
  const originalExtraction = normalizeMemoryExtraction(original.memory_extraction);
  const draftExtraction = normalizeMemoryExtraction(draft.memory_extraction);
  if (JSON.stringify(originalExtraction) !== JSON.stringify(draftExtraction)) {
    patch.memory_extraction = draftExtraction;
  }
  const origCategories = normalizeMemoryCategories(original.memory_categories);
  const draftCategories = normalizeMemoryCategories(draft.memory_categories);
  if (JSON.stringify(origCategories) !== JSON.stringify(draftCategories)) {
    patch.memory_categories = draftCategories;
  }
  const origRetrieval = normalizeRetrievalConfig(original.retrieval_config);
  const draftRetrieval = normalizeRetrievalConfig(draft.retrieval_config);
  if (JSON.stringify(origRetrieval) !== JSON.stringify(draftRetrieval)) {
    patch.retrieval_config = draftRetrieval;
  }
  const origDecay = normalizeMemoryDecay(original.memory_decay);
  const draftDecay = normalizeMemoryDecay(draft.memory_decay);
  if (JSON.stringify(origDecay) !== JSON.stringify(draftDecay)) {
    patch.memory_decay = draftDecay;
  }
  return patch as AgentConfigPatchInput;
}

/* ------------------------------------------------------------------ *
 * Typed API clients
 * ------------------------------------------------------------------ */

export const agentConfigApi = {
  getCatalog: () => apiFetch<CatalogPayload>("/api/v1/companions/config/catalog"),

  getConfig: (agentId: string) =>
    apiFetch<AgentConfigBundle>(`/api/v1/companions/${encodeURIComponent(agentId)}/config`),

  createConfig: async (agentId: string, overrides?: AgentConfigPatchInput) => {
    assertMem0Only(overrides ?? {});
    return apiFetch<AgentConfigBundle>(`/api/v1/companions/${encodeURIComponent(agentId)}/config`, {
      method: "POST",
      body: JSON.stringify(overrides ?? {}),
    });
  },

  updateConfig: async (agentId: string, patch: AgentConfigPatchInput, expectedVersion: number) => {
    assertMem0Only(patch);
    return apiFetch<AgentConfigBundle>(`/api/v1/companions/${encodeURIComponent(agentId)}/config`, {
      method: "PATCH",
      body: JSON.stringify({ ...patch, expected_version: expectedVersion }),
    });
  },

  getEffective: (agentId: string) =>
    apiFetch<EffectiveConfig>(`/api/v1/companions/${encodeURIComponent(agentId)}/config/effective`),

  previewExtraction: (agentId: string, memoryExtraction: MemoryExtractionConfig) =>
    apiFetch<ExtractionPreviewResponse>(
      `/api/v1/companions/${encodeURIComponent(agentId)}/config/extraction-preview`,
      {
        method: "POST",
        body: JSON.stringify({ memory_extraction: memoryExtraction }),
      },
    ),

  suggestInstructions: (
    agentId: string,
    payload: {
      business_brief: string;
      languages?: string[];
      detail_level?: ExtractionDetailLevel;
      writer_model_id?: string | null;
      existing_draft?: MemoryExtractionConfig;
    },
  ) =>
    apiFetch<AssistInstructionsResponse>(
      `/api/v1/companions/${encodeURIComponent(agentId)}/config/suggest-instructions`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    ),

  suggestCategories: (
    agentId: string,
    payload: {
      business_brief: string;
      existing_categories?: string[];
      writer_model_id?: string | null;
    },
  ) =>
    apiFetch<AssistCategoriesResponse>(
      `/api/v1/companions/${encodeURIComponent(agentId)}/config/suggest-categories`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    ),

  modelComparison: () =>
    apiFetch<ModelComparisonResponse>("/api/v1/companions/config/model-comparison"),

  previewMigration: async (agentId: string, targetEngine: NewAgentEngineId) => {
    assertMem0Only({ engine: targetEngine });
    return apiFetch<MigrationPreviewReport>(
      `/api/v1/companions/${encodeURIComponent(agentId)}/config/migration/preview`,
      {
        method: "POST",
        body: JSON.stringify({ target_engine: targetEngine, dry_run: true }),
      },
    );
  },

  getMigrationReport: (agentId: string) =>
    apiFetch<MigrationStatusReport>(
      `/api/v1/companions/${encodeURIComponent(agentId)}/config/migration/report`,
    ),

  rehearseRollback: (agentId: string) =>
    apiFetch<RollbackPlan>(
      `/api/v1/companions/${encodeURIComponent(agentId)}/config/migration/rollback/rehearse`,
      {
        method: "POST",
        body: JSON.stringify({ dry_run: true }),
      },
    ),

  executeRollback: (agentId: string, opts: { confirm: true; reason?: string }) =>
    apiFetch<RollbackResult>(
      `/api/v1/companions/${encodeURIComponent(agentId)}/config/migration/rollback`,
      {
        method: "POST",
        body: JSON.stringify(opts),
      },
    ),
};

/** The PUT body for the Operator Console's AI policy form: the loaded policy plus the admin's edits. When
 *  set, the rollout switch goes through exactly as loaded or chosen; when absent it is left out and the server keeps it. */
export function buildClientPolicyUpdate(
  draft: ClientPolicy,
  form: {
    expectedVersion: number;
    dailyLimitUsdPico: ClientPolicy["daily_limit_usd_pico"];
    monthlyLimitUsdPico: ClientPolicy["monthly_limit_usd_pico"];
    emergencyAllowanceUsdPico: ClientPolicy["emergency_allowance_usd_pico"];
    alertThresholdsPct: ClientPolicy["alert_thresholds_pct"];
    alertChannels: ClientPolicy["alert_channels"];
  },
): ClientPolicyUpdateInput {
  return {
    allowed_reply_models: draft.allowed_reply_models,
    allowed_writer_models: draft.allowed_writer_models,
    allowed_engines: draft.allowed_engines.filter(isNewAgentEngine),
    allowed_presets: draft.allowed_presets,
    allow_advanced_timing: draft.allow_advanced_timing,
    allow_specialised_writers: draft.allow_specialised_writers,
    allow_small_talk: draft.allow_small_talk,
    allow_fallbacks: draft.allow_fallbacks,
    allow_sharing: false,   // not available yet: the server refuses it (sharing_not_available)
    allow_retention_edit: draft.allow_retention_edit,
    allow_unverified_models: draft.allow_unverified_models,
    release_b_rollout_enabled: draft.release_b_rollout_enabled,
    settings_enabled: draft.settings_enabled ?? false,
    runtime_enabled: draft.runtime_enabled ?? false,
    provider_routes: draft.provider_routes,
    default_funding_source: draft.default_funding_source,
    credit_fallback_enabled: draft.credit_fallback_enabled,
    credit_fallback_sources: draft.credit_fallback_sources,
    daily_limit_usd_pico: form.dailyLimitUsdPico,
    monthly_limit_usd_pico: form.monthlyLimitUsdPico,
    emergency_allowance_usd_pico: form.emergencyAllowanceUsdPico,
    budget_timezone: draft.budget_timezone.trim() || "UTC",
    alert_thresholds_pct: form.alertThresholdsPct,
    alert_channels: form.alertChannels,
    max_retention_memory_days: draft.max_retention_memory_days,
    max_retention_chat_days: draft.max_retention_chat_days,
    expected_version: form.expectedVersion,
  };
}

export const operatorAgentPolicyApi = {
  getCatalog: () => operatorFetch<CatalogPayload>("/api/v1/operator/ai-policy/catalog"),

  getPolicy: (tenantId: string) =>
    operatorFetch<ClientPolicy>(`/api/v1/operator/clients/${encodeURIComponent(tenantId)}/ai-policy`),

  putPolicy: (tenantId: string, input: ClientPolicyUpdateInput) =>
    operatorFetch<ClientPolicy>(`/api/v1/operator/clients/${encodeURIComponent(tenantId)}/ai-policy`, {
      method: "PUT",
      body: JSON.stringify(withoutRetiredEngines(input)),
    }),

  listCredentialRefs: async (tenantId: string): Promise<CredentialRefPublic[]> => {
    const res = await operatorFetch<{ items?: Record<string, unknown>[] } | Record<string, unknown>[]>(
      `/api/v1/operator/clients/${encodeURIComponent(tenantId)}/ai-policy/credentials`,
    );
    const rows = Array.isArray(res) ? res : res.items ?? [];
    return rows.map(toSafeCredentialDisplay);
  },

  addCredentialRef: async (tenantId: string, input: CredentialRefInput): Promise<CredentialRefPublic> => {
    const refViolation = findSecretViolation(input.secret_ref, "secret_ref");
    if (refViolation) throw new Error(refViolation);
    if (input.workspace_tag) {
      const tagViolation = findSecretViolation(input.workspace_tag, "workspace_tag");
      if (tagViolation) throw new Error(tagViolation);
    }
    const safeInput: CredentialRefInput = {
      ...input,
      masked_tail: maskSecretValue(input.masked_tail),
      workspace_tag: input.workspace_tag?.trim() || null,
    };
    const res = await operatorFetch<Record<string, unknown>>(
      `/api/v1/operator/clients/${encodeURIComponent(tenantId)}/ai-policy/credentials`,
      {
        method: "POST",
        body: JSON.stringify(safeInput),
      },
    );
    return toSafeCredentialDisplay(res);
  },

  deleteCredentialRef: (tenantId: string, credId: string) =>
    operatorFetch<CredentialRefPublic>(
      `/api/v1/operator/clients/${encodeURIComponent(tenantId)}/ai-policy/credentials/${encodeURIComponent(credId)}`,
      { method: "DELETE" },
    ),

  getAuditEvents: (tenantId: string, agentId?: string) => {
    const qs = agentId ? `?agent_id=${encodeURIComponent(agentId)}` : "";
    return operatorFetch<ConfigAuditResponse>(
      `/api/v1/operator/clients/${encodeURIComponent(tenantId)}/ai-policy/audit${qs}`,
    );
  },

  /** Existing live operator route in backend/app/routes/operator.py. */
  getStuckMemory: (tenantId: string) =>
    operatorFetch<StuckMemoryResponse>(`/api/v1/operator/clients/${encodeURIComponent(tenantId)}/memory/stuck`),

  acceptMemoryCharge: (tenantId: string, chargeId: number) =>
    operatorFetch<{ ok: boolean }>(
      `/api/v1/operator/clients/${encodeURIComponent(tenantId)}/memory/charges/${chargeId}/accept`,
      { method: "POST" },
    ),

  retryMemoryTurn: (tenantId: string, seq: number) =>
    operatorFetch<{ ok: boolean }>(
      `/api/v1/operator/clients/${encodeURIComponent(tenantId)}/memory/turns/${seq}/retry`,
      { method: "POST" },
    ),
};

/* ------------------------------------------------------------------ *
 * UNIT TESTS ONLY — NEVER use these fixtures as live API fallbacks!
 * Runtime components must show explicit error/unavailable states on
 * live API failure instead of falling back to fixture data.
 * Mirrors backend/app/companion/config_catalog.py 1:1.
 * ------------------------------------------------------------------ */

/** @internal UNIT TESTS ONLY — never use as a live API fallback. */
export const CATALOG_FIXTURE: CatalogPayload = {
  catalog_version: CATALOG_VERSION,
  preset_version: PRESET_VERSION,
  suggested_presets: { "ta-en": "companion", ta: "tamil_specialist", en: "balanced" },
  engines: [
    { id: "mem0_oss", label: "Mem0 Native", new_agent_allowed: true },
    { id: "card", label: "Card V1 (legacy / rollback)", new_agent_allowed: false },
  ],
  embedding: {
    model_id: FIXED_EMBEDDING_MODEL,
    dimensions: FIXED_EMBEDDING_DIMS,
    default_route: FIXED_EMBEDDING_DEFAULT_ROUTE,
    allowed_routes: ["google_byok", "direct_google"],
    verified: false,
    notes:
      "Fixed embedding target for Mem0 Native. Direct Gemini API by default; never mix incompatible vectors or silently re-embed.",
  },
  models: [
    {
      key: "deepseek-v4.1-flash-1214",
      model_id: "deepseek/deepseek-v4.1-flash-1214",
      display_name: "DeepSeek V4.1 Flash 1214",
      provider: "deepseek",
      can_reply: true,
      can_write: true,
      default_route: "openrouter",
      allowed_routes: ["openrouter"],
      verification_status: "offline_verified",
      evaluation_status: "partial_exam",
      lifecycle_status: "active",
    },
    {
      key: "gpt-6-luna-standard",
      model_id: "openai/gpt-6-luna",
      display_name: "GPT-6 Luna Standard",
      provider: "openai",
      can_reply: true,
      can_write: true,
      default_route: "openrouter_standard",
      allowed_routes: ["openrouter_standard"],
      service_tier: "default",
      verification_status: "offline_verified",
      evaluation_status: "partial_exam",
      lifecycle_status: "active",
      notes: "Standard service tier only — never Luna Flex.",
    },
    {
      key: "gemini-3.1-flash-lite",
      model_id: "google/gemini-3.1-flash-lite",
      display_name: "Gemini 3.1 Flash Lite",
      provider: "google",
      can_reply: true,
      can_write: false,
      default_route: "google_byok",
      allowed_routes: ["google_byok", "direct_google"],
      verification_status: "unverified",
      evaluation_status: "not_evaluated",
      lifecycle_status: "active",
      notes: "Reply only. Default Google BYOK via OpenRouter.",
    },
    {
      key: "gemini-3.5-flash-lite",
      model_id: "google/gemini-3.5-flash-lite",
      display_name: "Gemini 3.5 Flash Lite",
      provider: "google",
      can_reply: true,
      can_write: true,
      default_route: "google_byok",
      allowed_routes: ["google_byok", "direct_google"],
      verification_status: "unverified",
      evaluation_status: "not_evaluated",
      lifecycle_status: "active",
      notes: "Default Google BYOK via OpenRouter.",
    },
    {
      key: "gemini-3.6-flash",
      model_id: "google/gemini-3.6-flash",
      display_name: "Gemini 3.6 Flash",
      provider: "google",
      can_reply: true,
      can_write: false,
      default_route: "google_byok",
      allowed_routes: ["google_byok", "direct_google"],
      verification_status: "unverified",
      evaluation_status: "not_evaluated",
      lifecycle_status: "active",
      notes: "Default Google BYOK via OpenRouter.",
    },
    {
      key: "gemini-3.8-flash",
      model_id: "google/gemini-3.8-flash",
      display_name: "Gemini 3.8 Flash",
      provider: "google",
      can_reply: true,
      can_write: false,
      default_route: "google_byok",
      allowed_routes: ["google_byok", "direct_google"],
      verification_status: "unverified",
      evaluation_status: "not_evaluated",
      lifecycle_status: "active",
      notes: "Default Google BYOK via OpenRouter.",
    },
    {
      key: "claude-haiku-5.5",
      model_id: "anthropic/claude-haiku-5.5",
      display_name: "Claude Haiku 5.5",
      provider: "anthropic",
      can_reply: true,
      can_write: true,
      default_route: "anthropic_byok",
      allowed_routes: ["anthropic_byok", "direct_anthropic"],
      verification_status: "offline_verified",
      evaluation_status: "partial_exam",
      lifecycle_status: "active",
      notes: "Default Anthropic BYOK via OpenRouter.",
    },
    {
      key: "claude-sonnet-5.5",
      model_id: "anthropic/claude-sonnet-5.5",
      display_name: "Claude Sonnet 5.5",
      provider: "anthropic",
      can_reply: true,
      can_write: false,
      default_route: "anthropic_byok",
      allowed_routes: ["anthropic_byok", "direct_anthropic"],
      verification_status: "offline_verified",
      evaluation_status: "partial_exam",
      lifecycle_status: "active",
      notes: "Default Anthropic BYOK via OpenRouter.",
    },
    {
      key: "claude-sonnet-5.6",
      model_id: "anthropic/claude-sonnet-5.6",
      display_name: "Claude Sonnet 5.6",
      provider: "anthropic",
      can_reply: true,
      can_write: false,
      default_route: "anthropic_byok",
      allowed_routes: ["anthropic_byok", "direct_anthropic"],
      verification_status: "unverified",
      evaluation_status: "not_evaluated",
      lifecycle_status: "active",
      notes: "Default Anthropic BYOK via OpenRouter.",
    },
    {
      key: "meta-muse-ember-1.1",
      model_id: "meta/muse-ember-1.1",
      display_name: "Meta Muse Ember 1.1",
      provider: "meta",
      can_reply: true,
      can_write: true,
      default_route: "openrouter",
      allowed_routes: ["openrouter"],
      verification_status: "unverified",
      evaluation_status: "not_evaluated",
      lifecycle_status: "active",
    },
    {
      key: "meta-muse-glimmer-1.5",
      model_id: "meta/muse-glimmer-1.5",
      display_name: "Meta Muse Glimmer 1.5",
      provider: "meta",
      can_reply: true,
      can_write: true,
      default_route: "openrouter",
      allowed_routes: ["openrouter"],
      verification_status: "unverified",
      evaluation_status: "not_evaluated",
      lifecycle_status: "active",
    },
    {
      key: "qwen3.8-27b",
      model_id: "qwen/qwen3.8-27b",
      display_name: "Qwen 3.8 27B",
      provider: "qwen",
      can_reply: true,
      can_write: true,
      default_route: "openrouter",
      allowed_routes: ["openrouter"],
      verification_status: "unverified",
      evaluation_status: "not_evaluated",
      lifecycle_status: "active",
    },
    {
      key: "inkling-2-small",
      model_id: "thinkingmachines/inkling-2-small",
      display_name: "Inkling 2 Small",
      provider: "thinkingmachines",
      can_reply: true,
      can_write: true,
      default_route: "openrouter",
      allowed_routes: ["openrouter"],
      verification_status: "unverified",
      evaluation_status: "not_evaluated",
      lifecycle_status: "active",
    },
    {
      key: "inkling-2-mini",
      model_id: "thinkingmachines/inkling-2-mini",
      display_name: "Inkling 2 Mini",
      provider: "thinkingmachines",
      can_reply: true,
      can_write: true,
      default_route: "openrouter",
      allowed_routes: ["openrouter"],
      verification_status: "unverified",
      evaluation_status: "not_evaluated",
      lifecycle_status: "active",
    },
  ],
  presets: [
    {
      id: "economy",
      label: "Economy",
      version: PRESET_VERSION,
      writer_model_id: "deepseek/deepseek-v4.1-flash-1214",
      reply_model_id: "deepseek/deepseek-v4.1-flash-1214",
      engine: "mem0_oss",
      description: "Lowest-cost preset using DeepSeek 1214 for replies and memory writing on Mem0 Native.",
    },
    {
      id: "balanced",
      label: "Balanced",
      version: PRESET_VERSION,
      writer_model_id: "openai/gpt-6-luna",
      reply_model_id: "deepseek/deepseek-v4.1-flash-1214",
      engine: "mem0_oss",
      description: "GPT-6 Luna Standard writer with DeepSeek 1214 replies on Mem0 Native.",
    },
    {
      id: "companion",
      label: "Companion",
      version: PRESET_VERSION,
      writer_model_id: "openai/gpt-6-luna",
      reply_model_id: "google/gemini-3.8-flash",
      engine: "mem0_oss",
      target_language: "ta-en",
      target_style: "Natural conversational Tanglish",
      description: "Warm conversational Tanglish replies on Gemini 3.8 Flash with GPT-6 Luna Standard writer.",
    },
    {
      id: "tamil_specialist",
      label: "Tamil Specialist",
      version: PRESET_VERSION,
      writer_model_id: "openai/gpt-6-luna",
      reply_model_id: "google/gemini-3.8-flash",
      engine: "mem0_oss",
      target_language: "ta",
      target_style: "Proper Tamil script",
      description: "Proper Tamil replies on Gemini 3.8 Flash with GPT-6 Luna Standard writer.",
    },
    {
      id: "claude",
      label: "Claude",
      version: PRESET_VERSION,
      writer_model_id: "anthropic/claude-haiku-5.5",
      reply_model_id: "anthropic/claude-sonnet-5.5",
      engine: "mem0_oss",
      description: "Claude Haiku 5.5 writer with Claude Sonnet 5.5 replies on Mem0 Native.",
    },
    {
      id: "premium",
      label: "Premium",
      version: PRESET_VERSION,
      writer_model_id: "openai/gpt-6-luna",
      reply_model_id: "anthropic/claude-sonnet-5.6",
      engine: "mem0_oss",
      description: "GPT-6 Luna Standard writer with Claude Sonnet 5.6 replies on Mem0 Native.",
    },
    {
      id: "custom",
      label: "Custom",
      version: PRESET_VERSION,
      writer_model_id: null,
      reply_model_id: null,
      engine: null,
      description: "Permitted choice of writer model, reply model, and engine.",
    },
  ],
};

/** @internal UNIT TESTS ONLY — never use as a live API fallback. */
export const SAMPLE_POLICY_FIXTURE: ClientPolicy = {
  tenant_id: "tenant-demo",
  policy_version: 1,
  allowed_reply_models: [
    "deepseek/deepseek-v4.1-flash-1214",
    "google/gemini-3.8-flash",
    "anthropic/claude-sonnet-5.5",
  ],
  allowed_writer_models: [
    "openai/gpt-6-luna",
    "deepseek/deepseek-v4.1-flash-1214",
    "anthropic/claude-haiku-5.5",
  ],
  allowed_engines: ["mem0_oss"],
  allowed_presets: ["balanced", "economy", "companion", "claude", "custom"],
  allow_advanced_timing: true,
  allow_specialised_writers: true,
  allow_small_talk: false,
  allow_fallbacks: true,
  allow_sharing: false,
  allow_retention_edit: true,
  allow_unverified_models: false,
  provider_routes: {
    google: "google_byok",
    anthropic: "anthropic_byok",
    embedding: FIXED_EMBEDDING_DEFAULT_ROUTE,
  },
  default_funding_source: "anril_managed",
  credit_fallback_enabled: false,
  credit_fallback_sources: [],
  daily_limit_usd_pico: 10 * UNITS_PER_USD,
  monthly_limit_usd_pico: 100 * UNITS_PER_USD,
  emergency_allowance_usd_pico: 0,
  budget_timezone: "UTC",
  alert_thresholds_pct: [80, 95, 100],
  alert_channels: [],
  max_retention_memory_days: 365,
  max_retention_chat_days: 90,
};

/** @internal UNIT TESTS ONLY — never use as a live API fallback. */
export const SAMPLE_AGENT_CONFIG_FIXTURE: AgentConfig = {
  tenant_id: "tenant-demo",
  agent_id: "agent-1",
  config_version: 1,
  preset_id: "balanced",
  preset_version: PRESET_VERSION,
  memory_enabled: true,
  engine: "mem0_oss",
  reply_model_id: "deepseek/deepseek-v4.1-flash-1214",
  writer_mode: "single",
  writer_model_id: "openai/gpt-6-luna",
  specialised_writers: null,
  embedding_model_id: FIXED_EMBEDDING_MODEL,
  embedding_dims: FIXED_EMBEDDING_DIMS,
  extraction_timing: {
    mode: "per_exchange",
    batch_size: null,
    inactivity_seconds: null,
    max_delay_seconds: null,
  },
  language: "ta-en",
  small_talk_enabled: false,
  small_talk_model_id: null,
  reply_fallback_chain: [],
  writer_fallback_chain: [],
  retention_memory_days: null,
  retention_chat_days: null,
  sharing_enabled: false,
};

/** @internal UNIT TESTS ONLY — never use as a live API fallback. */
export const SAMPLE_EFFECTIVE_CONFIG_FIXTURE: EffectiveConfig = {
  tenant_id: "tenant-demo",
  agent_id: "agent-1",
  mode: "release_b",
  config_version: 1,
  policy_version: 1,
  engine: "mem0_oss",
  memory_enabled: true,
  preset_id: "balanced",
  preset_version: PRESET_VERSION,
  reply_model_id: "deepseek/deepseek-v4.1-flash-1214",
  reply_route: "openrouter",
  reply_funding_source: "anril_managed",
  writer_mode: "single",
  writer_model_id: "openai/gpt-6-luna",
  specialised_writers: null,
  writer_routes: { "openai/gpt-6-luna": "openrouter_standard" },
  writer_funding_source: "anril_managed",
  embedding_model_id: FIXED_EMBEDDING_MODEL,
  embedding_dims: FIXED_EMBEDDING_DIMS,
  embedding_route: FIXED_EMBEDDING_DEFAULT_ROUTE,
  embedding_funding_source: "anril_managed",
  extraction_timing: {
    mode: "per_exchange",
    batch_size: null,
    inactivity_seconds: null,
    max_delay_seconds: null,
  },
  language: "ta-en",
  small_talk_enabled: false,
  small_talk_model_id: null,
  reply_fallback_chain: [],
  writer_fallback_chain: [],
  retention_memory_days: null,
  retention_chat_days: null,
  sharing_enabled: false,
  budget_eligible: true,
  dispatch_allowed: true,
  unavailable_reasons: [],
};

/** @internal UNIT TESTS ONLY — never use as a live API fallback. */
export const SAMPLE_MIGRATION_PREVIEW_FIXTURE: MigrationPreviewReport = {
  agent_id: "legacy-1",
  source_engine: "card",
  target_engine: "mem0_oss",
  dry_run: true,
  generated_at: "2026-12-23T00:00:00Z",
  eligible_count: 42,
  excluded_count: 3,
  conflict_count: 1,
  expected_paid_ops: 45,
  expected_paid_ops_note: "Estimated embedding and extraction API calls during migration (not a final invoice).",
  conflicts: [
    {
      code: "duplicate_fact_candidate",
      summary: "1 person has overlapping legacy card notes that require review before merging.",
      count: 1,
      severity: "warning",
    },
  ],
  irrecoverable_differences: [
    "Legacy single-block memory card formatting is flattened into structured vector facts.",
    "Original extraction timestamps prior to v2 are approximated from conversation dates.",
  ],
  can_proceed: true,
};

/** @internal UNIT TESTS ONLY — never use as a live API fallback. */
export const SAMPLE_STUCK_MEMORY_FIXTURE: StuckMemoryResponse = {
  charges: [],
  turns: [],
};
