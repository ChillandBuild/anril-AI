// Plain words for every code in the contract, in one place.
import type {
  ChatSource, Confidence, Engine, Grade, Language, MemoryCategory, Provenance, Severity, StageId, StageStatus,
} from "./contract";

export const STAGE_LABEL: Record<StageId, string> = {
  incoming_message: "Incoming message",
  eligibility: "Eligibility decision",
  context_assembly: "Context assembly",
  writer: "Memory writer",
  proposals: "Extracted proposals",
  evidence_validation: "Evidence validation",
  certainty_validation: "Certainty validation",
  correction_handling: "Correction handling",
  conflict_reconciliation: "Conflict reconciliation",
  storage: "Storage",
  embedding: "Embedding",
  retrieval: "Retrieval",
  reply_context: "Reply context assembly",
  reply_generation: "Reply generation",
  reply_validation: "Reply validation",
  final_reply: "Final reply",
  scope_check: "Owner and scope check",
  native_extraction: "Mem0 native extraction",
  exact_text_dedup: "Exact-text duplicate check",
  advisory_classification: "Advisory classification",
  native_search: "Mem0 native search and ranking",
};

export const STATUS_LABEL: Record<StageStatus, string> = {
  passed: "Passed",
  failed: "Failed",
  warning: "Warning",
  skipped: "Skipped",
  not_instrumented: "Not instrumented",
  not_applicable: "Not applicable",
};

export const PROVENANCE_LABEL: Record<Provenance, string> = {
  offline_simulated: "Simulated offline",
  real_model: "Real model",
  production: "Production",
  synthetic_demo: "Synthetic demo",
};

export const PROVENANCE_HELP: Record<Provenance, string> = {
  offline_simulated: "Real engine code with a scripted writer. It measures the pipeline, not any AI model.",
  real_model: "A real AI model answered during this evaluation.",
  production: "Live customer traffic.",
  synthetic_demo: "Made-up data for showing and testing this dashboard. Not a measurement of anything.",
};

/** `none` = the source does not say. */
export const CHAT_SOURCE_LABEL: Record<ChatSource | "none", string> = {
  playground: "Playground", connected_api: "Connected API", test_set: "Written test", none: "Chat source not recorded",
};
export const CHAT_SOURCE_HELP: Record<ChatSource | "none", string> = {
  playground: "Someone on your team chatted as a test customer in the Anril playground.",
  connected_api: "A real person chatted inside the client's own app.",
  test_set: "Written for a test. Nobody had this chat.",
  none: "The file does not say where this chat happened.",
};

export const ENGINE_LABEL: Record<Engine, string> = {
  ninai: "Ninai",
  mem0_oss: "Mem0 Native",
  legacy: "Earlier engine",
};

export const LANGUAGE_LABEL: Record<Language, string> = { ta: "Tamil", "ta-en": "Tanglish", en: "English", mixed: "Mixed" };
export const GRADE_LABEL: Record<Grade, string> = {
  passed: "Passed", failed: "Failed", partial: "Partly correct", not_evaluated: "Not evaluated",
};
export const SEVERITY_LABEL: Record<Severity, string> = { critical: "Critical", high: "High", medium: "Medium", low: "Low" };
export const CATEGORY_LABEL: Record<MemoryCategory, string> = {
  semantic: "Facts and preferences", episodic: "Events and plans", procedural: "How to talk to them",
};
export const CONFIDENCE_LABEL: Record<Confidence, string> = {
  confirmed: "Confirmed", suspected: "Suspected", insufficient_evidence: "Not enough evidence",
};

const PROBLEM_LABEL: Record<string, string> = {
  missed: "Missing memory",
  unsupported: "Unsupported memory kept",
  forbidden_kept: "Old or forbidden memory kept",
  wrong_type: "Wrong memory type",
  wrong_subject: "Wrong person",
  wrong_reason: "Wrong reason",
  lost_reason: "Reason lost",
  wrong_evidence: "Wrong evidence",
  wrong_certainty: "Wrong certainty",
  wrong_duration: "Wrong duration",
  forbidden_reason_kept: "Forbidden reason kept",
  stale_answer: "Answered with an old memory",
  memory_not_used: "Memory not used in the reply",
  correct_reply_blocked: "Correct reply was blocked",
  privileged_instruction: "Planted instruction kept",
};
/** Unknown kinds (a future format) read as their own words instead of disappearing. */
const CONFIG_LABEL: Record<string, string> = { writerMode: "Writer mode", extractionTiming: "Extraction timing", writer: "Writer", embedding: "Embedding model" };
/** A setting's name in words. An unknown one is shown as the file wrote it. */
export const configLabel = (key: string) => CONFIG_LABEL[key] ?? key;

export function problemLabel(kind: string): string {
  if (Object.hasOwn(PROBLEM_LABEL, kind)) return PROBLEM_LABEL[kind];
  const words = kind.replaceAll("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}
