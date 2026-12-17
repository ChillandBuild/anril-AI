// Options, labels and API shapes shared by the Configuration tabs.

export type RetrievalMode = "semantic" | "keyword" | "hybrid";
export type ReplyLanguageMode = "mirror" | "tanglish" | "english" | "tamil" | "tanglish_escalate_tamil";
export type OwnerWhatsappMode = "off" | "menus" | "ai";
export type ShopOrderMode = "web" | "chat";
export type VoiceSettingKey = "ai_voice_reply_speaker";
export const IDLE_CLOSE_DAYS_MIN = 2;
export const IDLE_CLOSE_DAYS_MAX = 90;
export const IDLE_CLOSE_DAYS_DEFAULT = 30;

export type MediaRecommendationSettingKey = "ai_media_recommendations_enabled" | "catalog_ai_max_images_ceiling";

export type ReplyModelId = "google/gemini-3.1-flash-lite" | "google/gemini-3.5-flash-lite" | "google/gemini-3.8-flash";

export type AiProviderKey = "gemini" | "jina";

// Replies run on Gemini only; Jina does knowledge-base and catalog search. Each needs its
// own API key per client -- there is no platform-wide fallback key. (Same model list as
// REPLY_MODELS in backend/app/services/ai_reply.py.)
export const AI_PROVIDERS: { key: AiProviderKey; label: string; credKey: string; settingKey: string; note?: string }[] = [
  { key: "gemini", label: "Gemini", credKey: "ai_gemini", settingKey: "gemini_api_key" },
  { key: "jina", label: "Jina", credKey: "ai_jina", settingKey: "jina_api_key",
    note: "Used for knowledge-base and catalog search embeddings — no reply model choice for this provider." },
];

export const REPLY_MODELS: { id: ReplyModelId; label: string; provider: AiProviderKey; desc: string }[] = [
  { id: "google/gemini-3.1-flash-lite", label: "Gemini 3.1 Flash Lite", provider: "gemini", desc: "The default. Cheap and fast, good general quality." },
  { id: "google/gemini-3.5-flash-lite", label: "Gemini 3.5 Flash Lite", provider: "gemini", desc: "The newer Flash Lite generation." },
  { id: "google/gemini-3.8-flash", label: "Gemini 3.8 Flash", provider: "gemini", desc: "Stronger reasoning, about 3-4x the Flash Lite cost (price doubles 1 Jan 2027)." },
];

// Keys already surfaced as their own checkbox in the client sidebar (see ../../nav.ts's
// PRODUCT_NAV/TC_SUB_NAV toggleKey/featureKey values, plus the deps handleToggleFeature
// cascades in ../../page.tsx). Hidden here so this raw editor can't drift out of sync with
// those dedicated, cascade-aware controls -- this panel is only for flags with no UI of
// their own, e.g. a one-off client integration like AstroTamil's astro_bridge.
export const MANAGED_FEATURE_KEYS = new Set([
  "inbound_leads", "outbound_leads",
  "telecalling", "telecalling.upload", "telecalling.dialer", "telecalling.scheduled", "telecalling.notes",
  "whatsapp", "analytics", "sms",
  "owner_whatsapp",   // its own Off / Menus / AI control on the AI Behaviour tab
]);

// Ops-entered, not client self-service: astro_bridge_url/api_key are issued by the
// astrologer's own Django backend and astro_bridge_secret must match its
// AIRA_BRIDGE_SECRET, so setting this up is a coordination task between Aira's team
// and that platform's devs, not something a client's staff can meaningfully fill in
// themselves. Mirrors astro_bridge.py's exact 3 keys -- see get_setting() call sites.
// The secret has its own box (PartnerSecretBox): generated server-side, shown once.
export type AstroBridgeFieldKey = "astro_bridge_url" | "astro_bridge_api_key";

export const ASTRO_BRIDGE_FIELDS: { key: AstroBridgeFieldKey; label: string; secret: boolean; hint: string }[] = [
  { key: "astro_bridge_url", label: "Partner app base URL", secret: false, hint: "Base URL of the client's own app, e.g. https://app.example.com — no trailing slash. Only needed for expert hand-off." },
  { key: "astro_bridge_api_key", label: "Partner app API key", secret: true, hint: "Issued by the client's app. Anril sends it as X-API-Key on every hand-off push." },
];

export const RETRIEVAL_MODES: { id: RetrievalMode; label: string; desc: string }[] = [
  { id: "semantic", label: "Smart", desc: "Understands meaning & language (Tamil/English), even when a lead rephrases. Recommended." },
  { id: "keyword", label: "Exact words", desc: "Matches the exact words in your documents. Fastest, no AI cost — weaker on reworded questions." },
  { id: "hybrid", label: "Best of both", desc: "Blends meaning + exact words for the highest accuracy." },
];

// Forced modes bypass the script-mismatch safety net entirely (there's nothing to
// "correct" -- the reply script is intentional), so they always send exactly what the
// model generates. Only "mirror" keeps the auto-regeneration check that catches a reply
// drifting to the wrong script.
export const REPLY_LANGUAGE_MODES: { id: ReplyLanguageMode; label: string; desc: string }[] = [
  { id: "mirror", label: "Mirror lead's language", desc: "Matches whatever the lead writes in — English, Tamil script, or Tanglish. Default." },
  { id: "tanglish", label: "Tanglish only", desc: "Always replies in Tanglish (Tamil words in Roman letters), regardless of what the lead writes in." },
  { id: "tanglish_escalate_tamil", label: "Tanglish, lock to Tamil on request", desc: "Replies in Tanglish by default. If the lead asks — in Tamil script — to be spoken to in Tamil, permanently switches to native Tamil script for the rest of that conversation. A lead simply answering in Tamil script does not trigger the switch." },
  { id: "english", label: "English only", desc: "Always replies in English, regardless of what the lead writes in." },
  { id: "tamil", label: "Tamil script only", desc: "Always replies in native Tamil script, regardless of what the lead writes in." },
];

// Anril in WhatsApp: the owner (and staff whose role allows it) run the business from their own phone, writing to the
// business's own primary WhatsApp number. Set only by the Anril team
// (PATCH /operator/clients/{id}/owner-whatsapp); the client's own Settings cannot change it.
export const OWNER_WHATSAPP_MODES: { id: OwnerWhatsappMode; label: string; desc: string }[] = [
  { id: "off", label: "Off", desc: "Nobody can connect a phone. Connected phones are treated as normal customers and get no alerts." },
  { id: "menus", label: "Taps only", desc: "Taps, typed numbers and their own words. No AI, so no AI cost. A typed sentence gets the menu back." },
  { id: "ai", label: "Taps + AI", desc: "Everything in Taps only, plus typed sentences like \"parotta now 25\". Up to about 9 paise per typed message; \"menu\" and taps stay free." },
];

// How the client's customers order from its Online shop. Set only by the Anril team (config key shop_order_mode).
export const SHOP_ORDER_MODES: { id: ShopOrderMode; label: string; desc: string }[] = [
  { id: "web", label: "Web link", desc: "View catalogue sends the shop link; the customer orders on a web page. Every client starts here." },
  { id: "chat", label: "In chat", desc: "The customer browses, fills a cart and pays inside WhatsApp, with pickup and accept-first if the client turns them on." },
];

// Gemini's full set of prebuilt TTS voices. Only "Kore" has been live-tested for Tamil/
// Tanglish accent authenticity (see subsystem-notes.md 2026-07-13/14) -- the others carry
// the same language-handling capability (Gemini's TTS is LLM-native, not phoneme-based
// per-voice), but their specific vocal character for Tanglish hasn't been individually
// verified.
export const VOICE_SPEAKERS = [
  { value: "Kore", label: "Kore (Firm) -- live-tested for Tamil" },
  { value: "Zephyr", label: "Zephyr (Bright)" },
  { value: "Puck", label: "Puck (Upbeat)" },
  { value: "Charon", label: "Charon (Informative)" },
  { value: "Fenrir", label: "Fenrir (Excitable)" },
  { value: "Leda", label: "Leda (Youthful)" },
  { value: "Orus", label: "Orus (Firm)" },
  { value: "Aoede", label: "Aoede (Breezy)" },
  { value: "Callirrhoe", label: "Callirrhoe (Easy-going)" },
  { value: "Autonoe", label: "Autonoe (Bright)" },
  { value: "Enceladus", label: "Enceladus (Breathy)" },
  { value: "Iapetus", label: "Iapetus (Clear)" },
  { value: "Umbriel", label: "Umbriel (Easy-going)" },
  { value: "Algieba", label: "Algieba (Smooth)" },
  { value: "Despina", label: "Despina (Smooth)" },
  { value: "Erinome", label: "Erinome (Clear)" },
  { value: "Algenib", label: "Algenib (Gravelly)" },
  { value: "Rasalgethi", label: "Rasalgethi (Informative)" },
  { value: "Laomedeia", label: "Laomedeia (Upbeat)" },
  { value: "Achernar", label: "Achernar (Soft)" },
  { value: "Alnilam", label: "Alnilam (Firm)" },
  { value: "Schedar", label: "Schedar (Even)" },
  { value: "Gacrux", label: "Gacrux (Mature)" },
  { value: "Pulcherrima", label: "Pulcherrima (Forward)" },
  { value: "Achird", label: "Achird (Friendly)" },
  { value: "Zubenelgenubi", label: "Zubenelgenubi (Casual)" },
  { value: "Vindemiatrix", label: "Vindemiatrix (Gentle)" },
  { value: "Sadachbia", label: "Sadachbia (Lively)" },
  { value: "Sadaltager", label: "Sadaltager (Knowledgeable)" },
  { value: "Sulafat", label: "Sulafat (Warm)" },
];

/** One Settings > Auto-Reply row (backend automation_guards.source_rows). null = the row has no such switch. */
export interface AutoReplySourceRow {
  key: string;
  label: string;
  group: "channel" | "lead";
  hint: string;
  ai: boolean | null;
  template: boolean | null;
}

export type AutoReplyMaster = "ai_auto_reply_enabled" | "instant_templates_enabled";

export interface ConfigData {
  master_prompt: string;
  business_description: string;
  credentials_status: Record<string, "configured" | "incomplete" | "not_configured">;
  // Optional: an older backend doesn't send it until it redeploys.
  partner_app?: {
    url_set: boolean;
    api_key_set: boolean;
    secret_set: boolean;
    url_saved_at: string | null;
    api_key_saved_at: string | null;
    secret_saved_at: string | null;
  };
  auto_reply_sources?: AutoReplySourceRow[];
  settings: {
    ai_auto_reply_enabled: boolean;
    instant_templates_enabled?: boolean;
    ai_voice_reply_enabled: boolean;
    ai_voice_reply_speaker?: string | null;
    ai_media_recommendations_enabled?: boolean;
    catalog_ai_max_images_ceiling?: number | string | null;
    kb_retrieval_mode: RetrievalMode;
    ai_reply_model: ReplyModelId | null;
    reply_language_mode: ReplyLanguageMode;
    owner_whatsapp_mode?: OwnerWhatsappMode;   // optional: an older backend doesn't send it
    shop_order_mode?: ShopOrderMode;
    deal_idle_close_days?: number | null;
  };
}

export interface CallingProviderData {
  tenant_id: string;
  calling_provider: "telecmi" | "sim_basic";
  telecalling_enabled: boolean;
}

export const CRED_LABELS: Record<string, string> = {
  whatsapp: "WhatsApp (Meta)",
  telegram: "Telegram",
  instagram: "Instagram",
  facebook: "Facebook",
};

// Legacy/superseded credential_status keys, kept in the API response for backward
// compatibility but shown elsewhere instead of the generic Messaging Channels grid --
// per-provider AI keys render inside the AI Integrations section, and telecalling status
// is covered by the Calling Provider card on the same tab.
export const CRED_KEYS_HANDLED_ELSEWHERE = new Set(["ai", "ai_gemini", "ai_jina", "telecalling"]);
