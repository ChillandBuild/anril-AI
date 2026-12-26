import { apiFetch, type CompanionReply } from "@/lib/api";
import type { MemoryCategoriesConfig, MemoryDecayConfig, RetrievalConfig } from "@/lib/agentConfigApi";

/** Trying other models in the Playground. Nothing here changes the live character. */

export type SetupSide = "s" | "a" | "b";
export type SetupMode = "single" | "compare";
export type SetupRole = "reply" | "writer" | "embedding" | "small_talk";

export interface SetupChoice {
  engine: string;
  writer_model_id: string;
  reply_model_id: string;
  /** Only when the client's policy allows fallbacks. [] = none. */
  reply_fallback_chain: string[];
  memory_categories?: MemoryCategoriesConfig;
  retrieval_config?: RetrievalConfig;
  memory_decay?: MemoryDecayConfig;
}

export interface LiveSetup extends SetupChoice {
  embedding: string;
  config_version: number;
  updated_at: string | null;
}

export interface SetupSideState {
  side: SetupSide;
  setup: SetupChoice;
  /** false = this side cannot answer; `reasons` say why in plain words. */
  usable: boolean;
  reasons: string[];
  /** Messages already answered on this side. Send it as `turn` with the next message. */
  turns: number;
  /** The conversation so far, so a page refresh loses nothing. */
  messages: { role: "user" | "assistant"; text: string; at: string | null }[];
}

export interface SetupSession {
  id: string;
  mode: SetupMode;
  created_at: string;
  sides: SetupSideState[];
}

export interface SetupsState {
  character: { id: string; name: string };
  live: LiveSetup;
  sessions: SetupSession[];
}

export interface EstimateRole {
  role: SetupRole;
  model: string;
  input_per_million_usd: number | null;
  output_per_million_usd: number | null;
  /** null = unknown, never shown as 0. */
  estimated_usd: number | null;
}

export interface SetupEstimate {
  setups: number;
  /** Per message. null when any part is unknown. */
  total_usd: number | null;
  sides: { side: SetupSide; roles: EstimateRole[]; total_usd: number | null }[];
  assumption: string;
  notices: string[];
}

export interface SuppliedMemory {
  id: string;
  text: string;
  date: string | null;
  score: number | null;
  categories?: string[];
  /** Deterministic surface-term overlap hint with the reply (never proof of causal use). */
  referenced?: boolean;
  matched_terms?: string[];
  usage_evidence?: "lexical_hint" | "included_only";
}

export interface SearchMemoriesBody {
  query: string;
  max_results?: number;
  min_relevance?: number;
  hybrid_enabled?: boolean;
  hybrid_semantic_weight?: number;
  rerank_enabled?: boolean;
  cross_language_enabled?: boolean;
  latest_valid_only?: boolean;
  decay_enabled?: boolean;
  categories?: string[];
}

export interface SearchMemoriesResult {
  id: string;
  text: string;
  score: number;
  date: string | null;
  categories: string[];
}

export interface SearchMemoriesResponse {
  side: SetupSide;
  query: string;
  mode: string;
  semantic_available: boolean;
  note: string;
  total_stored: number;
  diagnostics?: Record<string, unknown>;
  results: SearchMemoriesResult[];
}

export interface SetupReply {
  /** null when the model failed; `problem` then says why. */
  reply: CompanionReply | null;
  problem: string | null;
  turn: number;
  models_used: { role: SetupRole; model: string }[];
  latency_ms: number;
  supplied_memories: SuppliedMemory[];
}

export type CostState = "final" | "pending" | "unknown";

export interface RoleSpend {
  role: SetupRole;
  model: string;
  calls: number;
  input_tokens: number | null;
  output_tokens: number | null;
  cost_usd: number | null;
  cost_state: CostState;
  latency_ms: number | null;
}

export interface SideActivity {
  side: SetupSide;
  memories: { id: string; text: string; date: string | null }[];
  saves: { pending: number; failed: number; completed: number | null };
  spend: RoleSpend[];
  total_cost_usd: number | null;
  total_cost_state: CostState;
  /** Playground and live spending for this character, kept apart. */
  totals: { playground_usd: number | null; live_usd: number | null };
}

/** Refusals carry `detail` = {code, message}. Codes: already_answered, busy, saving, model_not_allowed, not_applicable. */
const base = (id: string) => `/api/v1/companions/${id}/playground-setups`;
const send = <T,>(url: string, method: "POST" | "PATCH" | "DELETE", body?: unknown) =>
  apiFetch<T>(url, { method, ...(body === undefined ? {} : { body: JSON.stringify(body) }) });

export const playgroundSetupsApi = {
  state: (id: string) => apiFetch<SetupsState>(base(id)),
  create: (id: string, body: { mode: SetupMode; setups: Partial<Record<SetupSide, SetupChoice>> }) =>
    send<{ session: SetupSession; estimate: SetupEstimate }>(base(id), "POST", body),
  erase: (id: string, session: string) => send<{ erased: true }>(`${base(id)}/${session}`, "DELETE"),
  reset: (id: string, session: string) => send<{ session: SetupSession }>(`${base(id)}/${session}/reset`, "POST", {}),
  /** Single mode only. `memories` says whether the test goes on with its memories or started fresh. */
  change: (id: string, session: string, setup: SetupChoice) =>
    send<{ session: SetupSession; memories: "kept" | "fresh"; estimate: SetupEstimate }>(`${base(id)}/${session}`, "PATCH", { setup }),
  newChat: (id: string, session: string) => send<{ session: SetupSession }>(`${base(id)}/${session}/new-chat`, "POST", {}),
  estimate: (id: string, session: string) => send<SetupEstimate>(`${base(id)}/${session}/estimate`, "POST", {}),
  chat: (id: string, session: string, side: SetupSide, body: { message: string; turn: number; reply_language?: string }) =>
    send<SetupReply>(`${base(id)}/${session}/sides/${side}/chat`, "POST", body),
  activity: (id: string, session: string, side: SetupSide) =>
    apiFetch<SideActivity>(`${base(id)}/${session}/sides/${side}/activity`),
  searchMemories: (id: string, session: string, side: SetupSide, body: SearchMemoriesBody) =>
    send<SearchMemoriesResponse>(`${base(id)}/${session}/sides/${side}/search-memories`, "POST", body),
};
