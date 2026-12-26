import { apiFetch } from "@/lib/api";
import type {
  MemoryCategoriesConfig,
  MemoryDecayConfig,
  MemoryExtractionConfig,
  RetrievalConfig,
} from "@/lib/agentConfigApi";

/** Applying tested models and memory settings to a live character, its settings history, and restore. */

export type ConfigField =
  | "engine"
  | "writer"
  | "reply"
  | "embedding"
  | "fallback"
  | "weekly_tidy"
  | "memory_extraction"
  | "memory_categories"
  | "retrieval_config"
  | "memory_decay"
  | "retention_memory_days"
  | "retention_chat_days"
  | "memory_expiration_date";

export interface ConfigProposal {
  engine?: string;
  writer_model_id?: string;
  reply_model_id?: string;
  /** [] = no fallback. Leave out = keep the live one. */
  reply_fallback_chain?: string[];
  weekly_tidy_enabled?: boolean;
  memory_extraction?: MemoryExtractionConfig;
  memory_categories?: MemoryCategoriesConfig;
  retrieval_config?: RetrievalConfig;
  memory_decay?: MemoryDecayConfig;
  retention_memory_days?: number | null;
  retention_chat_days?: number | null;
  memory_expiration_date?: string | null;
}

export interface ConfigNamed {
  id: string | null;
  name: string;
}

export interface ConfigPrice {
  input_per_million_usd: number;
  output_per_million_usd: number;
}

export interface ConfigReviewRow {
  field: ConfigField;
  label: string;
  current: ConfigNamed;
  /** The embedding row's name is "Unchanged". */
  proposed: ConfigNamed;
  changed: boolean;
  /** null = the catalogue has no price for this model. */
  current_price: ConfigPrice | null;
  proposed_price: ConfigPrice | null;
}

export interface ConfigReview {
  character: { id: string; name: string };
  business_name: string | null;
  /** Send this back on apply/restore. A newer live version means the change is refused. */
  base_version: number;
  summary: string;
  rows: ConfigReviewRow[];
  changed: ConfigField[];
  blockers: { code: string; message: string }[];
  can_apply: boolean;
  memory: { compatible: boolean; message: string };
  migration_needed: boolean;
  notes: string[];
}

export interface ConfigApplied {
  config_version: number;
  changed: ConfigField[];
  applied_at: string;
  /** true = this same change was already saved (a double click); nothing was saved twice. */
  already_applied: boolean;
}

export interface ConfigHistoryEntry {
  id: string;
  version: number;
  at: string;
  by: { id: string | null; name: string };
  origin: "Playground" | "Character settings" | "Restored" | "Created" | "Memory move";
  changed: { field: ConfigField | "other"; label: string; from: string | null; to: string | null }[];
  config: { engine: ConfigNamed; writer: ConfigNamed; reply: ConfigNamed; fallback: ConfigNamed[] };
  details?: {
    weekly_tidy?: ConfigNamed;
    memory_extraction?: ConfigNamed;
    memory_categories?: ConfigNamed;
    retrieval_config?: ConfigNamed;
    memory_decay?: ConfigNamed;
    retention_memory_days?: ConfigNamed;
    retention_chat_days?: ConfigNamed;
    memory_expiration_date?: ConfigNamed;
  };
  is_current: boolean;
  restorable: boolean;
  not_restorable_reason: string | null;
}

export interface ConfigHistory {
  character: { id: string; name: string };
  can_restore: boolean;
  entries: ConfigHistoryEntry[];
}

/** Refusals carry `detail` = {code, message}. Codes: config_changed, nothing_to_change, migration_required, not_applicable. */
export type ApplyOrigin = "playground" | "settings";

const path = (id: string, rest: string) => `/api/v1/companions/${id}/${rest}`;
const post = <T,>(url: string, body: unknown = {}) =>
  apiFetch<T>(url, { method: "POST", body: JSON.stringify(body) });

export const configChangesApi = {
  review: (id: string, proposed: ConfigProposal) => post<ConfigReview>(path(id, "config-changes/review"), { proposed }),
  apply: (id: string, body: { proposed: ConfigProposal; base_version: number; origin: ApplyOrigin }) =>
    post<ConfigApplied>(path(id, "config-changes/apply"), body),
  history: (id: string, limit = 50, includeDetails = true) =>
    apiFetch<ConfigHistory>(
      path(id, `config-history?limit=${limit}${includeDetails ? "&include_details=true" : ""}`),
    ),
  reviewRestore: (id: string, entryId: string) => post<ConfigReview>(path(id, `config-history/${entryId}/review`)),
  restore: (id: string, entryId: string, base_version: number) =>
    post<ConfigApplied>(path(id, `config-history/${entryId}/restore`), { base_version }),
};
