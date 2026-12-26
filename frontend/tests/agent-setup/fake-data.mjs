import { readFileSync } from "node:fs";
// Made-up data for the offline stand-in API. Every name here is invented.
export const CHAR_NEW = "cccccccc-0000-4000-8000-000000000001";
export const CHAR_OLD = "cccccccc-0000-4000-8000-000000000002";

// Copied from export_catalog() and price_at() in backend/app/companion/config_catalog.py (catalog.json).
const EXPORTED = JSON.parse(readFileSync(new URL("./catalog.json", import.meta.url), "utf8"));
export const LITE = "google/gemini-3.1-flash-lite";
export const LUNA = "openai/gpt-6-luna";
export const FLASH = "google/gemini-3.8-flash";
export const EMBED = EXPORTED.embedding.model_id;
/** EMBEDDING_TEXT_USD_PER_1M: what the operator's embedding price is set to. */
export const EMBED_PRICE = 0.2;

const { prices, embedding_usd_per_1m: _unused, ...catalog } = EXPORTED;
// The policy part is added per business by the real route.
export const CATALOG = {
  ...catalog,
  policy_configured: true,
  permissions: {
    allow_advanced_timing: false, allow_specialised_writers: false, allow_small_talk: false,
    allow_fallbacks: true, allow_sharing: false, allow_retention_edit: false,
    max_retention_memory_days: null, max_retention_chat_days: null,
  },
};

export const PRICES = Object.fromEntries(
  Object.entries(prices).map(([id, p]) => [id, p ? { input_per_million_usd: p[0], output_per_million_usd: p[1] } : null]),
);

const ENGINE_NAMES = { mem0_oss: "Mem0 Native", card: "Memory Card" };
export const nameOf = (id) => CATALOG.models.find((m) => m.model_id === id)?.display_name ?? ENGINE_NAMES[id] ?? id ?? "None";

export const companion = (id, name) => ({
  id, name, industry: "general", role: "Study helper", backstory: "Helps with homework.", speaking_style: "Friendly and short",
  sample_lines: [], goals: [], temperament: "Patient", default_mood: "warm", language: "en", model: LITE,
  small_talk_model: null, rules: [], knowledge_tag_id: null, knowledge_collection_id: null, full_main_resource: false,
  memory_level: 1, memory_engine: "card", history_messages: 10, privacy_mode: "standard", status: "draft",
  archived_at: null, created_at: "2026-12-01T09:00:00Z", updated_at: "2026-12-01T09:00:00Z",
});

export const liveConfig = (agent_id) => ({
  tenant_id: "aaaaaaaa-0000-4000-8000-000000000001", agent_id, config_version: 3, preset_id: "custom",
  preset_version: "2026-12-25.v1", memory_enabled: true, engine: "mem0_oss", reply_model_id: LITE,
  writer_mode: "single", writer_model_id: LUNA, specialised_writers: null, embedding_model_id: EMBED,
  embedding_dims: 768, extraction_timing: { mode: "per_exchange", batch_size: null, inactivity_seconds: null, max_delay_seconds: null },
  language: "en", small_talk_enabled: false, small_talk_model_id: null, reply_fallback_chain: [], writer_fallback_chain: [],
  retention_memory_days: null, retention_chat_days: null, sharing_enabled: false,
});

export const effectiveOf = (c, legacy) => ({
  ...c, mode: legacy ? "legacy_pinned" : "release_b", policy_version: 1, reply_route: "openrouter",
  reply_funding_source: "platform", writer_routes: null, writer_funding_source: "platform",
  embedding_route: "openrouter", embedding_funding_source: "platform", budget_eligible: true,
  dispatch_allowed: true, unavailable_reasons: [],
});

/** The saved history of one character: two versions before the live one. */
export const startHistory = () => [
  { id: "h1", version: 1, at: "2026-12-01T09:00:00Z", origin: "Created", by: "Priya Raman",
    config: { engine: "mem0_oss", writer: LUNA, reply: FLASH, fallback: [] }, changed: [], restorable: true, why: null },
  { id: "h2", version: 2, at: "2026-12-10T11:30:00Z", origin: "Playground", by: "Priya Raman",
    config: { engine: "mem0_oss", writer: "google/gemini-3.5-flash-lite", reply: "anthropic/claude-sonnet-5.5", fallback: [] },
    changed: [{ field: "reply", label: "Reply model", from: "Gemini 3.8 Flash", to: "Claude Sonnet 5.5" }],
    restorable: false, why: "Claude Sonnet 5.5 is not turned on for your business." },
  { id: "h3", version: 3, at: "2026-12-20T16:05:00Z", origin: "Character settings", by: "Arun Kumar",
    config: { engine: "mem0_oss", writer: LUNA, reply: LITE, fallback: [] },
    changed: [{ field: "writer", label: "Memory writer", from: "Gemini 3.5 Flash Lite", to: "GPT-6 Luna Standard" }],
    restorable: false, why: "This is the live version." },
];
