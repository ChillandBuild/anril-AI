import { ANSWER_VERDICTS, CONTRACT_VERSION, MEM0_STAGES, NINAI_STAGES, type AnswerVerdict, type IntegrationEvent } from "./contract";

// Fixed labels only. A server error or unrecognized field must never become display text.
const codes = new Set(`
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
`.trim().split(/\s+/));
export type LivePage = {
  contractVersion: typeof CONTRACT_VERSION;
  tenantId: string;
  events: IntegrationEvent[];
  nextCursor: string;
  hasMore: boolean;
};

export type ClientChoice = {id: string; label: string};
const fields = new Set(("contractVersion tenantId eventId engine stage outcome at chatSource traceId agentId " +
  "conversationId messageId configurationVersion memoryId modelId tokens billingOperationId latencyMs error verdict").split(" "));
const object = (v: unknown): v is Record<string, unknown> => !!v && typeof v === "object" && !Array.isArray(v);
const count = (v: unknown) => Number.isSafeInteger(v) && Number(v) >= 0;
const matches = (v: unknown, re: RegExp) => typeof v === "string" && re.test(v);
export const validCursor = (v: unknown): v is string =>
  typeof v === "string" && /^(0|[1-9]\d{0,18})$/.test(v) && BigInt(v) <= BigInt("9223372036854775807");

function validEvent(v: unknown, tenant: string): v is IntegrationEvent {
  if (!object(v) || Object.keys(v).some(k => !fields.has(k)) || v.contractVersion !== CONTRACT_VERSION ||
      v.tenantId !== tenant || !validCursor(v.eventId) || v.eventId === "0" ||
      !matches(v.traceId, /^[a-f0-9]{32}$/) || !["connected_api", "playground"].some(s => v.chatSource === s) ||
      !["passed", "failed", "skipped", "warning"].some(s => s === v.outcome)) return false;
  if ("verdict" in v && (v.stage !== "final_reply" || !ANSWER_VERDICTS.some(verdict => verdict === v.verdict))) return false;

  if (v.engine === "ninai") {
    if ((v.configurationVersion !== "card_v2" && v.configurationVersion !== "unified") ||
        !NINAI_STAGES.some(s => s === v.stage)) return false;
  } else if (v.engine !== "mem0_oss" || "configurationVersion" in v ||
             !MEM0_STAGES.some(s => s === v.stage && s !== "scope_check" && s !== "embedding")) return false;

  if (typeof v.at !== "string" || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)$/.test(v.at) ||
      !Number.isFinite(Date.parse(v.at)) || new Date(v.at).toISOString().slice(0,19) !== v.at.slice(0,19)) return false;
  for (const k of ["agentId", "messageId", "conversationId", "memoryId"]) {
    if (k in v && !matches(v[k], /^[a-f0-9]{32}$/)) return false;
  }
  if ("latencyMs" in v && !count(v.latencyMs)) return false;
  if ("modelId" in v && !matches(v.modelId, /^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}$/)) return false;
  if ("billingOperationId" in v && !matches(v.billingOperationId, /^[a-f0-9]{32}-[A-Za-z0-9_-]{1,96}$/)) return false;
  if ("tokens" in v) {
    const t = v.tokens;
    if (!object(t) || Object.keys(t).length !== 3 ||
        !["input","output","cached"].every(k => t[k] === null || count(t[k]))) return false;
  }
  if ("error" in v) {
    const e = v.error;
    if (!object(e) || Object.keys(e).length !== 2 || typeof e.code !== "string" ||
        !codes.has(e.code) || e.message !== e.code) return false;
  }
  return true;
}

export function answerVerdict(events: readonly IntegrationEvent[]): AnswerVerdict | "not_evaluated" {
  let verdict: AnswerVerdict | undefined;
  for (const event of events) {
    if (event.stage !== "final_reply" || event.verdict === undefined) continue;
    if (verdict !== undefined && verdict !== event.verdict) return "inconclusive";
    verdict = event.verdict;
  }
  return verdict ?? "not_evaluated";
}

export function parsePage(body: unknown, tenant: string, after: string, limit: number): LivePage | null {
  if (!object(body) || Object.keys(body).length !== 5 || body.tenantId !== tenant ||
      body.contractVersion !== CONTRACT_VERSION || !Array.isArray(body.events) || body.events.length > limit ||
      !validCursor(after) || typeof body.hasMore !== "boolean" || (body.hasMore && !body.events.length)) return null;
  let cursor = after;
  const seen = new Set<string>();
  const events: IntegrationEvent[] = [];
  for (const row of body.events) {
    if (!validEvent(row, tenant)) return null;
    if (seen.has(row.eventId)) continue;
    if (BigInt(row.eventId) <= BigInt(cursor)) return null;
    events.push(row);
    seen.add(row.eventId);
    cursor = row.eventId;
  }
  if (body.nextCursor !== cursor) return null;
  return {contractVersion: CONTRACT_VERSION, tenantId: tenant, events, nextCursor: cursor, hasMore: body.hasMore};
}
