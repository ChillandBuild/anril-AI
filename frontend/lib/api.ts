import { createClient } from "@/lib/supabase/client";
import { actingHeaders, currentActingTenant } from "@/lib/acting";
import type { ProfileResponse } from "@/app/dashboard/knowledge/profileSections";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "https://aira-ai-5tfr.onrender.com";
const MAX_LEADS_LIST_LIMIT = 200;

export async function getAuthHeaders(): Promise<Record<string, string>> {
  const supabase = createClient();
  const { data: { session } } = await supabase.auth.getSession();
  if (!session) return {};
  return { Authorization: `Bearer ${session.access_token}`, ...actingHeaders(currentActingTenant()) };
}

/** Filters shared by the leads list, its summary and the export, so the numbers match the table. */
export interface LeadFilters {
  segment?: string;
  /** Only people who have bought (sent as buyer=true). */
  buyer?: boolean;
  group_id?: string;
  /** The clickable KPI cards: "repeat" = bought 2+ times, "quiet" = bought before, not in 90 days. */
  bought?: "repeat" | "quiet";
  /** A caller id, "unassigned", or "ai_agent" (nobody assigned; Anril AI handles it). */
  assigned_to?: string;
  source_filter?: string;
  broadcast_id?: string;
  ad_campaign_id?: string;
  date_from?: string;
  date_to?: string;
  search?: string;
  reply_window?: "open" | "closed";
}

function leadFilterQuery(params: LeadFilters): URLSearchParams {
  const qs = new URLSearchParams();
  if (params.segment) qs.set("segment", params.segment);
  if (params.buyer) qs.set("buyer", "true");
  if (params.group_id) qs.set("group_id", params.group_id);
  if (params.bought) qs.set("bought", params.bought);
  if (params.search) qs.set("search", params.search);
  if (params.assigned_to) qs.set("assigned_to", params.assigned_to);
  if (params.source_filter) qs.set("source_filter", params.source_filter);
  if (params.broadcast_id) qs.set("broadcast_id", params.broadcast_id);
  if (params.ad_campaign_id) qs.set("ad_campaign_id", params.ad_campaign_id);
  if (params.date_from) qs.set("date_from", params.date_from);
  if (params.date_to) qs.set("date_to", params.date_to);
  if (params.reply_window) qs.set("reply_window", params.reply_window);
  return qs;
}

export interface LeadsSummary {
  people: number;
  leads: number;
  buyers: number;
  repeat_buyers: number;
  spent_paise: number;
  not_back_90: number;
  said_stop: number;
}

/** A group that fills itself: the All people filters it keeps re-checking (backend services/group_rules.py). */
export interface GroupRule {
  segment?: "A" | "B" | "C" | "D";
  buyer?: true;
  /** A "Came from" choice of the All people list (same values). */
  came_from?: string;
  source_filter?: "inbound" | "organic" | "meta_ads" | "broadcast";
  broadcast_id?: string;
  ad_campaign_id?: string;
  /** Added in the last N days (rolling). */
  added_days?: number;
  /** A caller id, "unassigned" or "ai_agent". */
  assigned_to?: string;
  reply_window?: "open" | "closed";
  bought?: "repeat" | "quiet";
  /** A Customers tag (matched ignoring case). */
  tag?: string;
  /** Total paid, in paise. Needs the deals.view permission to read or save. */
  spend_min_paise?: number;
  spend_max_paise?: number;
  /** Offers: a won order with any of these catalogue items (up to 50). */
  bought_item_ids?: string[];
  /** Offers: a won order in the last N days (1-730). */
  bought_within_days?: number;
}

export interface CustomerGroup {
  id: string;
  name: string;
  /** "picked" = people added by hand; "rule" = fills itself. */
  kind: "picked" | "rule";
  rule: GroupRule | null;
  /** The rule in words, with names filled in ("Hot · came from broadcast diwali_offer"). */
  rule_text: string | null;
  /** Everyone in it today, Said-stop people included. */
  member_count: number;
  /** The count could not be read just now (member_count is then 0). */
  count_unknown?: boolean;
  /** How many of them are on Said stop (nothing is sent to them). */
  stop_count: number;
  made_by: string | null;
  created_at: string;
  /** Where the group is used: "Reach", "Call IQ", "Follow-ups". Only on the list. */
  used_by?: string[];
  /** The rule has a spend filter this person may not see (no deals.view). */
  spend_hidden?: boolean;
}

/** How a person got on Said stop. null = before Anril recorded it. */
export type SaidStopSource = "stop_reply" | "chat_ai" | "call" | "staff" | "blocked" | null;

export interface SaidStopPerson {
  id: string;
  name: string | null;
  phone: string | null;
  opted_out_at: string | null;
  source: SaidStopSource;
  /** Broadcast name, what they wrote, the caller's or staff member's name. */
  detail: string | null;
  /** Staff blocked this person (they may also have said stop). */
  blocked?: boolean;
}

export interface SaidStopList {
  people: SaidStopPerson[];
  summary: {
    on_list: number;
    this_week: number;
    this_week_by_source: Record<string, number>;
    stopped_in_window: number;
    messaged_in_window: number;
    /** Percent; null when nobody was messaged in the window. */
    stop_rate: number | null;
    window_days: number;
  };
}

export type CustomerEvent =
  | { kind: "order"; at: string; stage: "quoted" | "awaiting_payment" | "won" | "lost"; number: number | null;
      amount_paise: number; items: string[]; source: string | null; payment_method: string | null;
      by: string | null; lost_reason: string | null }
  | { kind: "booking"; at: string; for: string | null; note: string | null }
  | { kind: "chat"; at: string; channel: string; inbound: number; outbound: number; ai_replies: number; team: string[] }
  | { kind: "call"; at: string; by: string | null; outcome: string | null; reason: string | null;
      seconds: number | null; direction: string | null; notes: string | null }
  | { kind: "broadcast"; at: string; name: string | null; status: string | null; reply: string | null }
  | { kind: "said_stop"; at: string; source: SaidStopSource; detail: string | null }
  | { kind: "joined"; at: string; source: string | null; ad: string | null };

export interface CustomerProfile {
  lead: {
    id: string; name: string | null; phone: string | null; source: string | null; ad_name: string | null;
    created_at: string | null; segment: string | null; score: number | null; handled_by: string | null;
    ai_enabled: boolean;
    wa_user_id?: string | null; wa_username?: string | null;
  };
  said_stop: { on_list: boolean; at: string | null; source: SaidStopSource; detail: string | null; do_not_call: boolean };
  totals: {
    spent_paise: number; orders_won: number; average_paise: number; last_bought_at: string | null;
    to_pay_paise: number; orders_waiting: number;
  };
  reached_on: { chat_days: Record<string, number>; calls: number; broadcasts: number; store_bills: number };
  timeline: CustomerEvent[];
  notes: { id: string; content: string | null; created_at: string; is_pinned: boolean; by: string | null }[];
  groups: { id: string; name: string; kind: "picked" | "rule" }[];
}

export interface Lead {
  id: string;
  phone: string | null;
  name: string | null;
  /** YYYY-MM-DD. Feeds the journeys start "It's their birthday" (migration 410). */
  birthday?: string | null;
  source: string;
  score: number;
  segment: "A" | "B" | "C" | "D";
  ai_enabled: boolean;
  opted_out: boolean;
  converted_at?: string | null;
  assigned_to?: string | null;
  /** Business this chat is about (null = none yet). Absent until migration 369 is live. */
  business_line_id?: string | null;
  needs_human_intervention?: boolean;
  tg_username?: string | null;
  ig_user_id?: string | null;
  /** WhatsApp username leads (no phone): Meta's WhatsApp ID and the @username. */
  wa_user_id?: string | null;
  wa_username?: string | null;
  fb_user_id?: string | null;
  ad_campaign_id?: string | null;
  created_at: string;
  last_message_content?: string | null;
  /** Who sent the last message (inbox rows); null when unknown. */
  last_message_direction?: "inbound" | "outbound" | null;
  last_message_is_ai?: boolean | null;
  pinned_at?: string | null;
  last_inbound_at?: string | null;
  broadcast_sent_at?: string | null;
  assigned_at?: string | null;
  broadcast_id?: string | null;
  template_name?: string | null;
  tag_name?: string | null;
  ad_campaign_name?: string | null;
  /** "from Google Ads · Diwali offer" / "from Meta ad · …" / "from QR · …" (v9.2). */
  came_from?: string | null;
  channel?: string | null;
  call_status?: LeadCallStatus | null;
  do_not_call?: boolean;
  needs_human_attention?: boolean;
  archived_at?: string | null;
  blocked_at?: string | null;
  escalation_reason?: string | null;
  collected_data?: Record<string, unknown> | null;
  /** Result of the chat (migration 272). Came / Paid comes from won deals or converted_at. */
  booked_at?: string | null;
  booked_for?: string | null;
  booking_note?: string | null;
  lost_at?: string | null;
  lost_reason?: string | null;
  team_seen_at?: string | null;
  /** Who archived / blocked the chat (migration 273); null on older rows. */
  archived_by_name?: string | null;
  /** How it was archived (migration 274): null = by a teammate, "idle_30d" = by itself after 30 quiet days. */
  archived_reason?: string | null;
  /** Bought at least once (any paid order or won deal). */
  is_buyer?: boolean;
  spent_paise?: number;
  last_activity_at?: string | null;
  /** Customer groups this person is in. */
  groups?: { id: string; name: string }[];
  /** Latest broadcast this person was in, with the interest it gave them. */
  broadcast_score?: { broadcast_id: string; broadcast_name: string | null; segment: string } | null;
  blocked_by_name?: string | null;
  blocked_reason?: string | null;
  /** Chats list only: 0 = needs you, 1 = Anril AI is handling, 2 = handled by the team. */
  inbox_group?: 0 | 1 | 2 | null;
  /** Chats list only: when the customer's unanswered message arrived. */
  waiting_since?: string | null;
  unread_count?: number;
  /** Chats list only: why the AI handed this chat to a person. */
  needs_reason?: string | null;
  /** Chats list only: the newest open deal -- what they want and for how much. */
  wants?: { items: string; total_paise: number; stage: string } | null;
}

export interface CatalogVariantGroup {
  id: string;
  tenant_id: string;
  name: string;
  item_type: string;
  created_at: string;
}

export interface CatalogItem {
  id: string;
  tenant_id: string;
  name: string;
  item_type: string;
  description: string | null;
  status: "draft" | "ready";
  created_at: string;
  updated_at: string;
  attributes: Record<string, string>;
  variant_group_id: string | null;
  /** true when the AI has indexed the item (the list sends a flag, not the vector). */
  embedding: boolean | string | null;
  price_paise: number | null;
  price_note: string | null;
  stock_quantity: number | null;
  gst_rate: number | null;
  held_quantity?: number;
  thumbnail_url?: string | null;
  cost_price_paise?: number | null;
  hsn_code?: string | null;
  low_stock_at?: number | null;
  /** Business this item belongs to (null = Shared). Absent until migration 369 is live. */
  business_line_id?: string | null;
  /** Batches & expiry switched on for this item. */
  tracks_batches?: boolean;
  /** Item page (migration 315): own advance (null = the shop's rule), what the AI may say. */
  advance_rule?: { kind: "none" | "percent" | "fixed"; value: number } | null;
  ai_share_price?: boolean;
  ai_max_discount_pct?: number;
  meta_sync_state?: "sending" | "synced" | "error" | "skipped" | null;
  meta_sync_error?: string | null;
  meta_pending?: boolean;
  // Items list only (routes/catalog._list_extras)
  sizes?: string[];
  colours?: string[];
  out_variants?: string[];
  low_variants?: string[];
  sold_30d?: number;
  waiting?: number;
}

export interface CatalogItemDetail extends CatalogItem {
  group_name: string | null;
  /** colour = the colour this photo shows; the AI never sends it while that colour is out of stock. */
  photos: { id: string; url: string; label: string | null; colour?: string | null }[];
  sold_this_month: number;
  waiting: number;
  public_url: string;
  sizes: string[];
  colours: string[];
  variants: CatalogVariantsGrid["variants"];
}

export type StockWhy = "stock_in" | "found" | "damaged" | "lost" | "supplier_return" | "count_wrong";

export interface MetaCatalogueStatus {
  connected: boolean;
  sync_on: boolean;
  catalog_name: string | null;
  counts: { synced: number; sending: number; error: number; skipped: number; waiting: number };
  last_synced_at: string | null;
}

export interface PublicItem {
  name: string;
  description: string | null;
  price_paise: number | null;
  price_note: string | null;
  in_stock: boolean;
  photos: string[];
  options: { size: string | null; colour: string | null; in_stock: boolean; price_paise: number | null }[];
  shop: { name: string; city: string };
  whatsapp: string | null;
}

export async function fetchPublicItem(id: string): Promise<PublicItem | null> {
  const res = await fetch(`${API_URL}/api/v1/public/items/${encodeURIComponent(id)}`);
  if (res.status === 404 || res.status === 422) return null;
  if (!res.ok) throw new Error("Couldn't load the item");
  return res.json();
}

export interface CatalogMedia {
  id: string;
  tenant_id: string;
  catalog_item_id: string;
  storage_path: string;
  label: string | null;
  sort_order: number;
  created_at: string;
  item_name?: string | null;
  url?: string;
}

export interface CatalogAiRules {
  can_recommend: boolean;
  can_send_images: boolean;
  max_images_per_reply: number;
  // Operator-set controls, read-only from the client side -- not part of the PATCH payload.
  feature_enabled: boolean;
  max_images_ceiling: number;
}

export interface SentCard {
  kind: "buttons" | "cta" | "list" | "flow" | "catalog";
  header_image?: string | null;
  header_text?: string | null;
  footer?: string | null;
  buttons?: string[];
  list_button?: string | null;
  rows?: string[];
  cta_label?: string | null;
}

export interface Message {
  id: string;
  lead_id: string;
  direction: "inbound" | "outbound";
  channel: string;
  content: string;
  is_ai_generated: boolean;
  reply_source?: "knowledge" | "ai" | null;
  meta_message_id?: string | null;
  media_url?: string | null;
  media_type?: "image" | "document" | "audio" | "video" | "sticker" | null;
  media_filename?: string | null;
  media_mime_type?: string | null;
  /** Bytes of the kept file (document card "PDF · 340 KB"). */
  media_size_bytes?: number | null;
  /** What the AI read in a photo or short PDF. */
  media_note?: string | null;
  /** The buttons / banner / link of a WhatsApp message Anril sent. */
  card?: SentCard | null;
  created_at: string;
  /** Real WhatsApp/Meta receipt: sent ✓, delivered ✓✓, read ✓✓ (blue), failed. */
  delivery_status?: "sent" | "delivered" | "read" | "failed" | null;
  delivery_error_title?: string | null;
  /** Meta's error code on a failed send, for plain words (lib/metaErrorText.ts). */
  delivery_error_code?: number | null;
  /** The teammate who sent an outbound reply (null for AI, automations and older rows). */
  sent_by_user_id?: string | null;
  sent_by_name?: string | null;
  /** A sent template's words; content keeps the "[Template: name]" marker. */
  template_text?: string | null;
  template_id?: string | null;
  meta_template_id?: string | null;
  template_name?: string | null;
  /** True when template_text is a best guess for an old message whose values were never saved. */
  template_text_guess?: boolean;
}

export interface Caller {
  id: string;
  name: string;
  phone: string | null;
  active: boolean;
  status?: "active" | "break" | "logged_out";
  status_changed_at?: string;
  target?: number;
  telecmi_agent_id?: string | null;
  has_telecmi_agent_password?: boolean;
  shift_start_hour?: number | null;
  shift_end_hour?: number | null;
  /** Call IQ team (null = in no team). Present once teams are switched on. */
  team_id?: string | null;
  team_name?: string | null;
}

/** Daily/monthly winner: 70% average score + 30% volume (calls vs the busiest telecaller). */
export interface Winner {
  caller_id: string;
  name: string;
  points: number;
  avg_score: number;
  total_calls: number;
  scored_calls: number;
  volume_points: number;
  min_scored_calls: number;
}

export interface CallerStats {
  calls_today: number;
  calls_this_week: number;
  conversion_rate_week: number;
  avg_duration_seconds: number | null;
  pending_hot_leads: number;
  /** Average of this IST month's scored calls; null until one is scored.
   *  Absent entirely for SIM clients -- they get no evaluation at all. */
  avg_score_month?: number | null;
  scored_calls_month?: number;
  total_calls_month: number;
  name: string;
  phone: string;
  status: string;
  caller_id: string;
}

/** Wrap-up v2 tap 1 (call_logs.manual_status). */
export type CallConnect = "connected" | "not_picked" | "busy" | "switched_off";
export type NoConnect = Exclude<CallConnect, "connected">;
/** Wrap-up v2 tap 2 (call_logs.outcome). */
export type CallResult =
  | "interested_booked" | "interested_needs_time" | "maybe_later" | "call_later" | "converted"
  | "not_interested" | "disqualified" | "wrong_number" | "language_barrier" | "do_not_call";
export type LeadCallStatus =
  | "new" | "trying" | "unreachable" | "hot" | "warm" | "cold" | "callback" | "converted"
  | "not_interested" | "disqualified" | "wrong_number" | "language_barrier" | "dnc";
export type OutcomeReason =
  | "price" | "already_bought" | "no_need" | "other" | "never_enquired" | "not_a_fit" | "not_decision_maker";
export type PreferredLanguage = "tamil" | "english" | "hindi" | "telugu" | "malayalam" | "kannada" | "other";
export type CallTemperature = "hot" | "warm" | "cold";

export interface WrapupPayload {
  manual_status: CallConnect;
  outcome: CallResult | null;
  notes: string | null;
  next_action_at: string | null;
  reason: OutcomeReason | null;
  preferred_language: PreferredLanguage | null;
  stop_messages: boolean;
  products: { catalog_item_id: string; qty: number }[];
  amount_paise: number | null;
  duration_seconds?: number;
  manual_started_at?: string;
  manual_ended_at?: string;
  /** "Next step booked" with a service and time picked: the backend makes a real booking. */
  booking?: { service_id: string; resource_id?: string; start_at: string } | null;
}

export interface WrapupBookingOptions {
  enabled: boolean;
  services: { id: string; name: string; duration_min: number }[];
}
export interface WrapupBookingTime {
  start_at: string;
  resource_id: string;
  resource_name: string;
}

/** What the AI thinks the wrap-up should be. Only ever pre-fills the form; the telecaller's Save is what counts. */
export interface AiSuggestion {
  version: number;
  manual_status: "connected";
  outcome?: CallResult;
  temperature?: "hot" | "warm" | "cold";
  visit?: { wanted: boolean; start_at: string | null; said: string | null };
  story?: string;
  topic?: string;
}

export interface WrapupContext {
  ai_suggestion?: AiSuggestion | null;
  connect_prefill: CallConnect | null;
  never_connected: boolean;
  failed_before: number;
  retry_suggestions: Record<NoConnect, string>;
}

export interface WrapupSaved {
  call_log_id: string;
  manual_status: CallConnect;
  outcome: CallResult | null;
  call_status: LeadCallStatus | null;
  next_action_at: string | null;
  deal_id: string | null;
  booking_id?: string | null;
  score: number | null;
  score_status: CallScoreStatus | null;
}

export interface SendDetailsVariable {
  key: string;
  role: "customer_name" | "business_name" | "details" | "next_step" | null;
  value: string;
}

export interface SendDetailsTemplate {
  id: string;
  name: string;
  language: string;
  body_text: string;
  variables: SendDetailsVariable[];
  /** IMAGE, VIDEO or DOCUMENT when the template opens with media; it goes out with the saved file. */
  header_media_type?: string | null;
  header_media_url?: string | null;
}

/** A template waiting to go out (or one that was not sent, kept visible for two days). */
export interface ScheduledTemplate {
  id: string;
  lead_id: string;
  template_name: string;
  /** The text as the customer will see it. */
  content: string;
  /** UTC ISO time. */
  send_at: string;
  status: "scheduled" | "sending" | "sent" | "failed" | "skipped" | "cancelled";
  /** Plain-words reason when it was not sent. */
  reason: string | null;
  created_at: string;
}

export type ScheduledOverviewStatus = "scheduled" | "sending" | "sent" | "failed" | "skipped" | "cancelled";

/** One template scheduled for one lead, as the Scheduled templates page lists it. */
export interface ScheduledOverviewTemplate {
  id: string;
  lead_id: string;
  lead_name: string | null;
  lead_phone: string | null;
  lead_source: string | null;
  template_name: string;
  /** The text as the customer will see it. */
  content: string;
  /** UTC ISO time. */
  send_at: string;
  status: ScheduledOverviewStatus;
  reason: string | null;
  created_by_name: string;
  /** Messages scheduled together from Segments share one batch. Null for a single message. */
  batch_id: string | null;
  batch_label: string | null;
}

/** A broadcast waiting in Outbound Leads (scheduled once, or a drip). */
export interface ScheduledOverviewBroadcast {
  id: string;
  ids: string[];
  kind: "scheduled" | "drip";
  template_name: string;
  /** UTC ISO time of the first send. */
  send_at: string;
  status: "scheduled" | "sending" | "sent" | "failed" | "cancelled";
  recipients: number;
  days: number;
  file_name: string | null;
  has_file: boolean;
  created_by_name: string;
  error: string | null;
}

export interface ScheduledOverview {
  templates: ScheduledOverviewTemplate[];
  broadcasts: ScheduledOverviewBroadcast[];
  can_change_templates: boolean;
  can_change_broadcasts: boolean;
}

export interface ScheduledBulkRequest {
  action: "cancel" | "restore" | "reschedule";
  template_ids: string[];
  broadcast_ids: string[];
  /** UTC ISO time. Required for "reschedule". */
  send_at?: string;
}

export interface ScheduledBulkResult {
  done: number;
  failed: { kind: "template" | "broadcast"; id: string; reason: string }[];
}

export type SendDetailsContext =
  | { available: false }
  | { available: true; window_open: boolean; last_inbound_at: string | null; free_text: string; templates: SendDetailsTemplate[] };

export interface TemplatePerformanceRow {
  template_name: string;
  broadcasts: number;
  sent: number;
  read: number;
  replied: number;
  hot_leads: number;
  last_sent: string | null;
}

export type CallGroup = "not_connected" | "very_short" | "early_exit" | "real_conversation";
export type CheckKey =
  | "opening" | "courtesy" | "questions" | "listening" | "product_info"
  | "doubts" | "clarity" | "next_step" | "decision" | "crm_update";
export type CheckLevel = "excellent" | "good" | "partial" | "poor" | "missing";

export interface CallCheck {
  key: CheckKey;
  full: number;
  level: CheckLevel | null;
  ai_level: CheckLevel | null;
  capped_by: "talk_share" | "interruptions" | "talk_share_and_interruptions" | "wrong_info" | "rude" | null;
  marks: number | null;
  reason: string | null;
  quote: string | null;
  time: string | null;
  proof_missing: boolean;
}

export interface CallSign { sign: number; speaker: "telecaller" | "customer"; quote: string; time: string }

export interface EarlyExitCheck {
  polite: boolean;
  rude_quote: string | null;
  enquiry_confirmed_early: boolean;
  expected_crm: "wrong_number" | "not_enquired" | "callback" | "language_barrier" | "voicemail" | "other";
  crm_matches: boolean | null;
  no_wrapup?: boolean;
}

export type ReportMood = "positive" | "neutral" | "negative";
export type ReportHandling = "handled" | "partly" | "dodged";
export type ReportDirection = "warmed" | "cooled";

/** Every report moment: `time` is the label ("02:40"), `start` the seconds to seek to. */
export interface ReportMoment {
  time: string;
  start: number;
  quote: string;
}
export interface ReportMoodPoint extends ReportMoment { mood: ReportMood }
export interface ReportTurningPoint extends ReportMoment { direction: ReportDirection; why: string }
export interface ReportObjection extends ReportMoment { handling: ReportHandling; why: string }
export interface ReportPromise extends ReportMoment { risky: boolean; why: string }
export interface ReportCoach extends ReportMoment { tip: string }
export type SpeechSegments = [number, number][];

/** Call Report v1. Manager review route only; every key is optional. */
export interface CallReport {
  report_version?: number;
  mood?: ReportMoodPoint[];
  turning_point?: ReportTurningPoint | null;
  objections?: ReportObjection[];
  promises?: ReportPromise[];
  coach?: ReportCoach | null;
  talk?: { longest_monologue_s?: number | null; dead_air_s?: number | null } | null;
  segments?: { telecaller?: SpeechSegments; customer?: SpeechSegments } | null;
}

/** v4 evaluation (CallIQ Steps 1-2). Older rows have no evaluation_version 4 and are not shown. */
export interface CallEvaluation {
  evaluation_version: number;
  rules_version?: string;
  group?: "early_exit" | "real_conversation";
  signs?: CallSign[];
  valid_sign_count?: number;
  early_exit_check?: EarlyExitCheck;
  checks?: CallCheck[];
  top_improve?: CheckKey[];
  tips?: string[];
  wrong_info?: { quote: string; time: string; kb_fact: string | null }[];
  unverified_claims?: string[];
  language_barrier?: boolean;
  /** D10: the AI's Hot/Warm/Cold reading replaced the telecaller's. */
  crm_correction?: { from: CallTemperature; to: CallTemperature } | null;
  /** Manager review route only. */
  report?: CallReport;
  /** The AI's wrap-up suggestion (only ever pre-fills the telecaller's form). */
  suggestion?: AiSuggestion | null;
}

export type CallAiStatus = "pending" | "transcribing" | "scoring" | "done" | "failed";
export type CallScoreStatus =
  | "processing" | "not_connected" | "very_short" | "early_exit" | "provisional" | "scored" | "failed";

export type CallAlertType =
  | "rude" | "wrong_info" | "crm_mismatch" | "no_proof" | "transcript_failed"
  | "language_barrier" | "lead_source_quality" | "tracks_swapped";

export interface CallAlert {
  id: string;
  type: CallAlertType;
  quote: string | null;
  detail: Record<string, unknown>;
  created_at: string;
  seen_at: string | null;
  caller_id: string | null;
  call_log_id: string | null;
  callers: { name: string | null } | null;
  call_logs: {
    id: string; created_at: string; duration_seconds: number | null; lead_id: string | null;
    leads: { name: string | null; phone: string | null } | null;
  } | null;
}

/** The full transcript never leaves the backend: only its first and last line. */
export interface TranscriptPreview {
  first: string;
  last: string | null;
  hidden_lines: number;
}

export interface PendingWrapupSummary {
  caller_id: string;
  name: string | null;
  pending_count: number;
  last_sync_at: string | null;
  has_sync_token: boolean;
  /** Aira Sync build the phone last reported; null = never reported (1.2 or older). */
  app_version: number | null;
  /** Newest published build from version.json; null if it couldn't be read. */
  latest_app_version: number | null;
}

export interface ReviewRange {
  start: string;
  end: string;
  callerId?: string | null;
}

function reviewQuery({ start, end, callerId }: ReviewRange): string {
  const qs = new URLSearchParams({ start, end });
  if (callerId) qs.set("caller_id", callerId);
  return qs.toString();
}

/** One lead in Call Review, with the telecaller's call and note totals for the range. */
export interface ReviewLead {
  id: string;
  name: string | null;
  phone: string | null;
  segment: "A" | "B" | "C" | "D" | null;
  assigned_to: string | null;
  assigned: boolean;
  calls: number;
  connected: number;
  talk_seconds: number;
  scored: number;
  score_sum: number;
  avg_score: number | null;
  early_exits: number;
  needs_review: boolean;
  notes: number;
  last_call_at: string | null;
  last_call: Pick<CallLog, "score" | "score_status" | "call_group" | "provider"> | null;
  last_activity_at: string | null;
}

export interface DialCheckRow {
  key: string;
  label: string;
  state: "ok" | "blocked" | "warn" | "not_checked";
  detail: string | null;
}

export interface DialCheck {
  customer: { id: string; name: string | null; segment: string | null; phone: string | null; came_from: string | null; source?: string | null; last_chat_at: string | null } | null;
  checks: DialCheckRow[];
  calling_from: "office" | "sim";
  can_call: boolean;
  blocked_reason: string | null;
}

export interface CallLog {
  id: string;
  lead_id: string | null;
  call_sid: string | null;
  duration_seconds: number | null;
  outcome: CallResult | null;
  disposition: string | null;
  manual_status?: CallConnect | null;
  recording_url: string | null;
  /** Absent entirely for SIM clients -- they get no evaluation at all. */
  score?: number | null;
  status: string;
  ai_summary: {
    course?: string;
    product?: string;
    budget?: string;
    timeline?: string;
    next_action?: string;
    sentiment?: string;
    brief?: string;
    objections?: string | string[];
    commitments?: string | string[];
    open_questions?: string | string[];
  } | null;
  /** Absent entirely for SIM clients -- they get no evaluation at all. */
  evaluation?: CallEvaluation | null;
  notes?: string | null;
  provider?: "telecmi" | "sim_basic";
  score_status?: CallScoreStatus | null;
  ai_status?: CallAiStatus | null;
  ai_error?: string | null;
  call_group?: CallGroup | null;
  talk_share?: number | null;
  interruption_count?: number | null;
  interruptions_per_5min?: number | null;
  score_final?: boolean;
  feedback_source?: "automatic" | "manual";
  manual_started_at?: string | null;
  manual_ended_at?: string | null;
  transcript_preview?: TranscriptPreview | null;
  direction?: "outgoing" | "incoming" | "missed" | null;
  feedback_at?: string | null;
  next_action_at?: string | null;
  outcome_reason?: OutcomeReason | null;
  preferred_language?: PreferredLanguage | null;
  ai_call_status?: CallTemperature | "none" | null;
  created_at: string;
  leads?: { phone: string | null; name: string | null } | null;
  callers?: { name: string | null } | null;
  caller_id?: string | null;
  /** Call Review only: a manager already sent this call's coach tip to the telecaller's bell. */
  tip_shared?: boolean;
}

export interface NoteWithLead {
  id: string;
  lead_id: string;
  caller_id: string | null;
  call_log_id: string | null;
  content: string;
  structured: {
    course?: string;
    product?: string;
    budget?: string;
    timeline?: string;
    next_action?: string;
    sentiment?: string;
    brief?: string;
  };
  is_pinned: boolean;
  tags?: string[];
  created_at: string;
  leads: { id: string; name: string | null; phone: string | null; wa_username?: string | null; wa_user_id?: string | null; segment: string; score: number; assigned_to: string | null } | null;
}

export interface SegmentTemplate {
  id: string;
  segment: "A" | "B" | "C" | "D";
  message: string;
  enabled: boolean;
  updated_at: string;
}

export interface BroadcastHistoryItem {
  timestamp: string;
  broadcast_id?: string;
  template_name: string;
  opt_in_source: string;
  sent: number;
  delivered: number;
  opened: number;
  failed: number;
  total_leads: number;
  number_used: string;
  csv_file_url?: string;
  csv_file_path?: string;
  csv_file_name?: string;
  tag_id?: string;
  tag_name?: string;
  hot?: number;
  warm?: number;
  cold?: number;
  replied_positive?: number;
  replied_negative?: number;
  replied_neutral?: number;
}

export interface BroadcastResult {
  total: number;
  sent: number;
  failed: number;
  skipped_window: number;
}

export interface MarketplaceStatus {
  connected: boolean;
  last_lead_at: string | null;
  leads_this_month: number;
}

/** An event key: one of the built-ins (interested, signed_up, purchased) or a tenant's own custom key. */
export type AutoMessageEvent = string;
export type AutoMessageVarSource =
  | "first_name" | "full_name" | "page_url" | "phone" | "extra" | "text";

export interface AutoMessageVariable {
  source: AutoMessageVarSource;
  key?: string | null;
  value?: string | null;
  fallback?: string | null;
}

/** A rule as stored (what POST / PATCH return). */
export interface AutoMessageRuleRow {
  id: string;
  event: AutoMessageEvent;
  template_id: string;
  variables: AutoMessageVariable[];
  button_param: AutoMessageVariable | null;
  enabled: boolean;
  created_at: string;
}

/** A rule as GET /rules returns it: the stored row plus two computed flags. */
export interface AutoMessageRule extends AutoMessageRuleRow {
  /** At least one message for this event has gone out. */
  has_sent: boolean;
  /** The rule's template is still APPROVED by Meta. */
  template_approved: boolean;
}

export interface AutoMessageBuiltinEvent {
  key: string;
  label: string;
  description: string;
}

export interface AutoMessageCustomEvent {
  id: string;
  key: string;
  label: string;
  description: string | null;
  created_at: string;
}

export interface AutoMessageEvents {
  builtin: AutoMessageBuiltinEvent[];
  custom: AutoMessageCustomEvent[];
  /** Most custom events a tenant may have. */
  limit: number;
}

export interface AutoMessageSetup {
  ingest_url: string | null;
  form_script_url: string | null;
  /** The tenant sends from its own server, so the hosted website form is off. */
  private_send_on: boolean;
}

export interface AutoMessageSummary {
  sent: number;
  failed: number;
  skipped: number;
}

export interface AutoMessageSendsPage {
  sends: AutoMessageSend[];
  has_more: boolean;
}

/** One row of Auto-Messages > Sent (backend routes/auto_messages_sent.py). */
export interface AutoMessageSentRow {
  source: "auto_message" | "scheduled_template" | "silence_nudge" | "follow_up";
  lead_id: string | null;
  name: string | null;
  phone: string | null;
  label: string;
  at: string;
  status: "delivered" | "read" | "sent" | "not_sent" | "will_retry";
  why: string | null;
  action: { kind: string; label: string; href: string | null };
}

export interface AutoMessageSentPage {
  today_not_sent: number;
  total: number;
  has_more: boolean;
  rows: AutoMessageSentRow[];
}

export interface AutoMessagePreviewResult {
  status: "sent" | "failed";
  reason: string | null;
}

export interface AutoMessageTemplate {
  id: string;
  name: string;
  category: string | null;
  language: string | null;
  body_text: string;
  header_media_type: string | null;
  variable_count: number;
  has_dynamic_button: boolean;
  buttons: string[];
}

export interface PrivateSendDay {
  day: string;
  event: string;
  template_id: string | null;
  template_name: string | null;
  sent: number;
  failed: number;
}

export interface PrivateSendStatus {
  enabled: boolean;
  key_prefix: string | null;
  reply_mode: "client" | "aira" | null;
  days: PrivateSendDay[];
}

export interface AutoMessageSend {
  id: string;
  lead_id: string | null;
  phone: string;
  name: string | null;
  /** null when an app sent a template ID directly (source "partner"). */
  event: AutoMessageEvent | null;
  source: "website" | "api" | "store" | "partner";
  template_name: string | null;
  /** Meta category and language of that template, for a friendly name (lib/templateName.ts). */
  template_category?: string | null;
  template_language?: string | null;
  status: "queued" | "sending" | "sent" | "failed" | "skipped";
  reason: string | null;
  send_at: string;
  sent_at: string | null;
  created_at: string;
}

/** The Segments table's filters; a broadcast reaches exactly the leads they match. */
export interface BroadcastFilters {
  segment?: string;
  search?: string;
  source_filter?: string;
  ad_campaign_id?: string;
  broadcast_id?: string;
  date_from?: string;
  date_to?: string;
  assigned_to?: string;
  reply_window?: "open" | "closed";
}

export interface BroadcastPreview {
  matching: number;
  reachable: number;
  outside_window: number;
  no_opt_in: number;
}

export interface WabaTemplate {
  id: string;
  name: string;
  category: string;
  status: string;
  body_text?: string | null;
}

export interface ReengagementStep {
  id: string;
  tenant_id: string;
  type: "campaign_reply";
  broadcast_id?: string | null;
  delay_hours: number;
  target_segments: string[];
  target_sources?: string[] | null;
  message_type: "freeform" | "template";
  message_content?: string | null;
  template_name?: string | null;
  template_variables?: string[] | null;
  fallback_template_name?: string | null;
  fallback_template_variables?: string[] | null;
  created_at: string;
}

/** The 11 lead sources a Lead Reply follow-up can be limited to. Empty list = every source. */
export type LeadReplySourceKey =
  | "whatsapp"
  | "meta_ads"
  | "google_ads"
  | "instant_forms"
  | "instagram"
  | "facebook"
  | "telegram"
  | "justdial"
  | "indiamart"
  | "website"
  | "upload";

export interface LeadReplyStep {
  /** Wait before this step: from the lead's last message (step 1) or from the step before. 1 minute to 30 days. */
  delay_minutes: number;
  message_type: "ai" | "text" | "template";
  message_content: string | null;
  template_name: string | null;
  template_variables: string[] | null;
  fallback_template_name: string | null;
  fallback_template_variables: string[] | null;
}

/** What a follow-up's wait counts from: the lead's last reply, our last message, or whichever came last. */
export type FollowUpClock = "last_reply" | "our_last" | "both";

export interface LeadReplyFollowUp {
  id: string;
  name: string;
  enabled: boolean;
  target_segments: ("A" | "B" | "C" | "D")[];
  target_sources: LeadReplySourceKey[];
  target_group_id: string | null;
  /** Instant forms to limit this follow-up to; empty = any form. */
  target_form_ids: string[];
  clock: FollowUpClock;
  stop_on_booked: boolean;
  stop_on_lost: boolean;
  steps: LeadReplyStep[];
  sent_count: number;
  created_at: string;
}

/** What POST and PUT take: a follow-up without the fields the server fills in. */
export type LeadReplyFollowUpBody = Omit<LeadReplyFollowUp, "id" | "sent_count" | "created_at">;

export interface LeadReplySettings {
  /** Most follow-up messages one lead gets in an India day, 1 to 10. */
  daily_cap: number;
}

export interface LeadReplyHistoryRow {
  id: string;
  lead_id: string;
  lead_name: string | null;
  lead_phone: string | null;
  lead_segment: string | null;
  source_label: string | null;
  step_number: number;
  what: string | null;
  status: "sent" | "sent_fallback" | "delivered" | "read" | "not_sent" | "failed" | "skipped_window" | "waiting" | "skipped";
  reason: string | null;
  why: string | null;
  sent_at: string;
}

export interface LeadReplyHistoryPage {
  data: LeadReplyHistoryRow[];
  total: number;
  page: number;
  per_page: number;
}

/** What happens when the steps run out: hand the lead back, or start again. */
export type CampaignAfterDone = "hand_back" | "restart";

/** A campaign follow-up has no lead-source or form filter: the broadcast already picks the people. */
export interface CampaignFollowUp extends Omit<LeadReplyFollowUp, "target_sources" | "target_form_ids"> {
  broadcast_id: string;
  /** "template · 27 Nov, 10:38 AM · 34 people"; null when the broadcast can't be read. */
  broadcast_label: string | null;
  after_done: CampaignAfterDone;
}

export type CampaignFollowUpBody = Omit<CampaignFollowUp, "id" | "sent_count" | "created_at" | "broadcast_label">;

export interface CampaignHistoryRow {
  id: string;
  lead_id: string;
  lead_name: string | null;
  lead_phone: string | null;
  step_number: number;
  what: string | null;
  status: "sent" | "sent_fallback" | "delivered" | "read" | "not_sent" | "waiting" | "skipped";
  why: string | null;
  sent_at: string;
}

export interface CampaignBroadcastOption {
  id: string;
  label: string;
}

export interface CampaignHistoryPage {
  data: CampaignHistoryRow[];
  total: number;
  page: number;
  per_page: number;
}

export interface ReengagementLog {
  id: string;
  step_id: string;
  lead_id: string;
  status: "sent" | "sent_fallback" | "skipped_window" | "failed";
  /** Plain words for a failed or skipped row (absent until migration 311 is applied). */
  reason?: string | null;
  sent_at: string;
  leads?: { name: string | null; phone: string; segment: string | null } | null;
}

export interface SituationCard {
  id: string;
  when: string;
  do: string;
  source: string | null;
  business_line_id: string | null;
  /** "Shared" or the business name. */
  line_name: string;
  updated_at: string | null;
  has_embedding: boolean;
}

export interface SituationList {
  cards: SituationCard[];
  total_chars: number;
  /** True while every card still goes into every reply (total under 2,500 characters). */
  all_in: boolean;
}

export interface SituationProblem {
  block: number | null;
  text: string;
  error: string;
}

export interface SituationVersion {
  id: string;
  item_id: string | null;
  when: string;
  do: string;
  reason: string | null;
  created_by: string | null;
  created_at: string;
}

export interface KnowledgeReadinessItem {
  key: "about" | "how_to_buy" | "prices" | "handover" | "who" | "job" | "never" | "hours_contact" | "questions" | "voice";
  label: string;
  level: "must" | "nice" | "optional";
  ok: boolean;
}

export interface KnowledgeDocContent {
  id: string;
  name: string;
  file_type: string;
  size_bytes: number;
  status: string;
  created_at: string;
  /** What Aira looks up from this file: its facts once sorted, the whole text before. */
  full_text: string;
  /** False for documents uploaded before the original file was kept — text only. */
  downloadable: boolean;
}

export type KnowledgeVersionReason =
  | "baseline"
  | "edit"
  | "upload"
  | "delete_document"
  | "restore";

export interface KnowledgeVersion {
  id: string;
  kind: "description" | "facts";
  document_id: string | null;
  content: string;
  reason: KnowledgeVersionReason;
  created_by: string | null;
  created_at: string;
}

export interface SystemStatus {
  has_meta: boolean;
  has_gemini: boolean;
  has_groq: boolean;
  supabase_url: string;
}

export interface AnalyticsOverview {
  daily_leads: { day: string; count: number }[];
  daily_leads_trend_pct: number | null;
  /** Older leads brought back by an ad, per day. Optional so a frontend
   *  deployed ahead of the backend renders Fresh-only instead of crashing. */
  returning_ad_leads_daily?: { day: string; count: number }[];
  daily_messages: { day: string; inbound: number; outbound: number; ai: number; human: number }[];
  funnel: { inquiries: number; engaged: number; hot: number; converted: number };
  ai_vs_human: { ai: number; human: number };
  unreplied_24h: number;
  converted_7d: number;
  converted_7d_trend_pct: number | null;
  converted_today: number;
  ai_handled_today: number;
  by_segment: Record<"A" | "B" | "C" | "D", number>;
  by_segment_today: Record<"A" | "B" | "C" | "D", number>;
  channel_breakdown: { whatsapp: number; instagram: number; facebook: number; telegram: number; upload: number; manual: number; indiamart?: number; justdial?: number; meta_form?: number; website?: number; api?: number; store?: number };
  channel_breakdown_today: { whatsapp: number; instagram: number; facebook: number; telegram: number; upload: number; manual: number; indiamart?: number; justdial?: number; meta_form?: number; website?: number; api?: number; store?: number };
  /** Leads created in the last 7 IST days (today included), same shape as the two above. Optional so a
   *  frontend deployed ahead of the backend falls back to today's breakdown. */
  channel_breakdown_7d?: { whatsapp: number; instagram: number; facebook: number; telegram: number; upload: number; manual: number; indiamart?: number; justdial?: number; meta_form?: number; website?: number; api?: number; store?: number };
  /** Chats today handed to a person because the AI had no answer (the AI report card's count). */
  couldnt_answer_today?: number;
  total_leads: number;
  ad_attributed_leads: number;
  ad_attributed_leads_today: number;
  new_hot_leads_7d: number;
  new_hot_leads_daily: { day: string; count: number }[];
  new_hot_leads_7d_trend_pct: number | null;
}

export interface FollowUpQueueItem {
  id: string;
  lead_id: string;
  cadence: "1d" | "1w" | "1m";
  status: string;
  scheduled_for: string;
  sent_at: string | null;
  message_preview: string | null;
  skip_reason: string | null;
  last_error: string | null;
  lead_name: string | null;
  phone: string | null;
  segment: "A" | "B" | "C" | "D" | null;
}

export interface FollowUpSummary {
  pending: number;
  due_now: number;
  sent_7d: number;
  failed_7d: number;
  skipped_7d: number;
  by_cadence: { cadence: "1d" | "1w" | "1m"; pending: number; due_now: number; sent_7d: number }[];
  queue: FollowUpQueueItem[];
}

export interface FollowUpRunResult {
  processed: number;
  sent: number;
  failed: number;
  skipped: number;
  summary: FollowUpSummary;
}

export interface CallbackBoardItem {
  id: string;
  lead_id: string;
  scheduled_for: string;
  message_preview: string | null;
  status: string;
  lead: {
    id: string;
    name: string | null;
    phone: string | null;
    segment: "A" | "B" | "C" | "D" | null;
    assigned_to: string | null;
    score: number | null;
  };
  assigned_caller: {
    id: string;
    name: string;
    status: "active" | "break" | "logged_out";
    is_on_call: boolean;
  } | null;
  scheduled_by: {
    id: string;
    name: string | null;
  } | null;
}

export interface AdCampaignInsight {
  id: string;
  platform: "instagram" | "facebook" | "google";
  campaign_name: string;
  external_campaign_id: string | null;
  spend_inr: number;
  total_leads: number;
  progressive_leads: number;
  conversion_count: number;
  engaged_count: number;
  hot_count: number;
  segment_mix: { A: number; B: number; C: number; D: number };
  progressive_rate: number;
  conversion_rate: number;
  engaged_rate: number;
  cost_per_lead: number | null;
  cost_per_conversion: number | null;
  budget_recommendation: "increase" | "hold" | "decrease";
  suggestions: string[];
  adset_examples: string[];
  creative_examples: string[];
}

export interface AdPerformanceSummary {
  totals: {
    campaigns: number;
    tracked_leads: number;
    tracked_leads_today: number;
    progressive_rate_7d: number;
    conversion_rate_7d: number;
    recommend_increase: number;
    recommend_decrease: number;
  };
  campaigns: AdCampaignInsight[];
}

export interface TeamMember {
  user_id: string;
  role: "owner" | "caller";
  role_id?: string | null;
  role_name?: string | null;
  permissions?: string[];
  full_name?: string | null;
  force_password_reset?: boolean;
  created_at: string;
  caller_profile: {
    id: string;
    name: string | null;
    phone: string | null;
    overall_score: number | null;
    active: boolean;
    telecmi_agent_id: string | null;
    team_id?: string | null;
    team_name?: string | null;
  } | null;
}

/** One Call IQ team with its telecallers and leaders (GET /api/v1/call-teams). */
export interface CallTeam {
  id: string;
  name: string;
  members: { caller_id: string; name: string | null; user_id: string | null }[];
  leaders: { user_id: string; name: string }[];
}

export interface CallTeamsResponse {
  data: CallTeam[];
  /** Telecallers in no team. Only sent to people who can change teams. */
  unteamed: { caller_id: string; name: string | null; user_id: string | null }[];
  can_manage: boolean;
  /** False until the teams update has been switched on for this client. */
  teams_ready: boolean;
}

export interface AttendanceDay {
  date: string;
  status: "present" | "absent" | "holiday" | "future";
}

export interface CallerAttendance {
  caller_id: string;
  days: AttendanceDay[];
  today_status: "present" | "absent" | "holiday" | "future";
}

export interface TeamAttendanceSummary {
  present_today: number;
  absent_today: number;
  attendance_rate_month: number;
}

export interface TeamAttendanceGridData {
  callers: { caller_id: string; name: string }[];
  days: string[];
  grid: Record<string, Record<string, "present" | "absent" | "holiday" | "future">>;
  summary: TeamAttendanceSummary;
}

export interface MyProfile {
  tenant_id: string;
  role: "owner" | "caller";
  role_id?: string | null;
  role_name?: string | null;
  role_slug?: string | null;
  permissions?: string[];
  force_password_reset?: boolean;
  caller_profile: {
    id: string;
    name: string | null;
    phone: string | null;
    overall_score: number | null;
  } | null;
}

export interface PermissionDef {
  key: string;
  label: string;
  group: string;
}

export interface ClientRole {
  id: string;
  tenant_id: string;
  name: string;
  slug: string | null;
  description: string | null;
  permissions: string[];
  is_system_template: boolean;
  is_telecaller: boolean;
  /** P112: what this role can do, by grid row key. Display only. */
  grid?: Record<string, boolean>;
  created_at: string;
  updated_at: string;
}

export interface RbacUser {
  user_id: string;
  full_name: string;
  email: string;
  role: "owner" | "caller";
  role_id: string | null;
  role_name: string;
  force_password_reset: boolean;
  created_at: string;
  caller_profile: TeamMember["caller_profile"];
  /** Read-only: teams are edited in Call IQ > Team. */
  team_id?: string | null;
  team_name?: string | null;
  leads_teams?: string[];
  /** v9.2 #48: one line from their role, e.g. "Can make calls and see leads". */
  can_do?: string;
  /** P112: plain area names this person's role works in, e.g. ["Chats", "Leads"]; the owner gets ["All"]. */
  works_in?: string[];
  on_leave_today?: boolean;
  leave_until?: string | null;
  /** This month's sales before GST, in paise. Only sent when you can view deals. */
  sales_paise?: number;
}

export interface AuditLogEntry {
  id: string;
  actor_user_id: string | null;
  actor_role: string | null;
  action: string;
  target_type: string;
  target_id: string | null;
  metadata: Record<string, unknown> | null;
  created_at: string;
  money?: boolean;
  amounts_hidden?: boolean; // the server took the rupee figures out of metadata for this viewer
}

export interface TelecallingAnalytics {
  calls_today: number;
  calls_this_week: number;
  avg_duration_seconds: number | null;
  outcome_breakdown: Record<CallResult, number>;
  conversions_today?: number;
  followups_scheduled?: number;
  manual_status_breakdown?: Record<CallConnect, number>;
  per_caller: {
    caller_id: string;
    name: string;
    calls_today: number;
    /** Today's calls marked connected (the team-wide connected rule). Optional: older backends omit it. */
    connected_today?: number;
    /** Average score of the selected window's scored calls. Absent entirely
     *  for SIM clients -- they get no evaluation at all. */
    overall_score?: number | null;
    scored_calls?: number;
    connect_rate?: number;
    avg_talk_seconds?: number | null;
    talk_minutes_today?: number;
    idle_minutes_today?: number;
    avg_gap_seconds?: number | null;
    longest_idle_seconds?: number | null;
    bunking_flag?: boolean;
    speed_to_lead_min?: number | null;
  }[];
  connect_rate?: number;
  avg_talk_seconds?: number | null;
  talk_minutes_today?: number;
  idle_minutes_today?: number;
  avg_gap_seconds?: number | null;
  longest_idle_seconds?: number | null;
  speed_to_lead_min?: number | null;
  quality_avg?: number | null;
}

/** One row of Settings > Auto-Reply (backend automation_guards.SOURCES). ai/template: has that switch. */
export interface AutoReplySource {
  key: string;
  label: string;
  group: "channel" | "lead";
  hint: string;
  ai: boolean;
  template: boolean;
  /** Credentials set for this channel or source (website and partner are always connected). */
  connected: boolean;
}

export interface TelecallingConfig {
  enabled?: boolean;
  calling_provider?: "telecmi" | "sim_basic";
  segments?: string[];
  channels?: string[];
  scripts?: Record<string, string>;
  assignment_mode?: "push" | "pull";
  max_call_attempts?: number;
}

export interface FunnelAnalytics {
  total_leads: number;
  by_segment: { A: number; B: number; C: number; D: number };
  by_source: { whatsapp: number; instagram: number; upload: number };
  leads_this_week: number;
  avg_score: number | null;
}

export interface AnalyticsOverviewExtended {
  /** Optional: older cached responses and the operator console's narrower
   *  fetches may not carry these, so callers must tolerate absence. */
  money?: CompareMoney;
  response_times?: CompareResponseTimes;
  daily_leads: { day: string; count: number }[];
  daily_messages: { day: string; inbound: number; outbound: number; ai: number; human: number }[];
  funnel: { inquiries: number; engaged: number; hot: number; converted: number };
  ai_vs_human: { ai: number; human: number };
  unreplied_24h: number;
  converted_7d: number;
  converted_today: number;
  ai_handled_today: number;
  by_segment: Record<"A" | "B" | "C" | "D", number>;
  channel_breakdown: { whatsapp: number; instagram: number; facebook: number; telegram: number; upload: number; manual: number; indiamart?: number; justdial?: number; meta_form?: number; website?: number; api?: number; store?: number };
  total_leads: number;
}

export interface MessagingAnalytics {
  sent_today: number;
  received_today: number;
  ai_reply_rate: number | null;
  reply_source_breakdown: { ai: number; knowledge: number; reengagement: number; manual: number; unknown: number };
  daily_messages: { day: string; inbound: number; outbound: number }[];
}

export interface TelecallingComparisonMetrics {
  calls: number;
  connect_rate: number;
  conversions: number;
  avg_talk_seconds: number;
  idle_minutes: number;
}

export interface TelecallingAnalyticsExtended {
  calls_today: number;
  calls_this_week: number;
  avg_duration_seconds: number | null;
  total_minutes_today: number;
  calls_attempted?: number;
  connected_calls?: number;
  followups_scheduled?: number;
  outcome_breakdown: Record<CallResult, number>;
  manual_status_breakdown: Record<CallConnect, number>;
  conversions_today?: number;
  per_caller: {
    caller_id: string;
    name: string;
    calls_today: number;
    /** Average score of the selected window's scored calls. Absent entirely
     *  for SIM clients -- they get no evaluation at all. */
    overall_score?: number | null;
    scored_calls?: number;
    total_minutes_today: number;
    conversion_rate: number | null;
    connect_rate?: number;
    avg_talk_seconds?: number | null;
    talk_minutes_today?: number;
    idle_minutes_today?: number;
    avg_gap_seconds?: number | null;
    longest_idle_seconds?: number | null;
    bunking_flag?: boolean;
    speed_to_lead_min?: number | null;
  }[];
  calls_per_hour: { hour: number; label: string; count: number }[];
  calls_per_slot: { slot: string; count: number; caller_counts: Record<string, number> }[];
  connect_rate?: number;
  avg_talk_seconds?: number | null;
  talk_minutes_today?: number;
  idle_minutes_today?: number;
  avg_gap_seconds?: number | null;
  longest_idle_seconds?: number | null;
  speed_to_lead_min?: number | null;
  quality_avg?: number | null;
  comparison?: {
    yesterday: TelecallingComparisonMetrics;
    avg_7d: TelecallingComparisonMetrics;
  };
}

export interface FunnelAnalyticsExtended {
  total_leads: number;
  by_segment: { A: number; B: number; C: number; D: number };
  by_source: { whatsapp: number; instagram: number; facebook: number; telegram: number; upload: number; manual: number; indiamart?: number; justdial?: number; meta_form?: number; website?: number; api?: number; store?: number };
  leads_this_week: number;
  avg_score: number | null;
  score_histogram: { range: string; count: number }[];
  hot_lead_aging: { bucket: string; count: number }[];
}


/** One point on the comparison overlay. Two periods of different lengths are
 *  aligned by position ("Day N"), not calendar date, so they can be compared. */
export interface ComparePoint {
  index: number;
  label: string;
  current_day: string | null;
  current: number | null;
  previous_day: string | null;
  previous: number | null;
}

export interface CompareMetric {
  current: number;
  previous: number;
  /** null when the previous period had no activity — that is new activity,
   *  not a percentage increase. */
  delta_pct: number | null;
}

/** Ad spend joined to attributed leads. Empty object when a tenant has no
 *  ad data — callers must tolerate missing keys. */
export interface CompareMoney {
  spend?: number;
  impressions?: number;
  clicks?: number;
  ad_leads?: number;
  ad_hot_leads?: number;
  cost_per_lead?: number | null;
  cost_per_hot_lead?: number | null;
}

export interface CompareResponseTimes {
  inbound_total?: number;
  answered?: number;
  p50_seconds?: number | null;
  p90_seconds?: number | null;
}

/** Segment transitions written by the scoring engine — "what the AI did". */
export interface CompareMovement {
  promoted: number;
  demoted: number;
  promoted_to_hot: number;
  flows: { from: string; to: string; total: number }[];
}

export interface ComparePeriod {
  start: string;
  end: string;
  summary: Record<string, number>;
  money: CompareMoney;
  response: CompareResponseTimes;
  movement: CompareMovement;
  /** Only populated on `current` -- per-day segment counts for the mix chart. */
  daily_segment_mix?: { day: string; hot: number; warm: number; cold: number; disqualified: number }[];
  /** Only populated on `current`. */
  heatmap?: { dow: number; hour: number; total: number }[];
}

export interface ComparePayload {
  preset: string;
  current: ComparePeriod;
  previous: ComparePeriod | null;
  summary_text: string | null;
  metrics: Record<string, CompareMetric>;
  money_metrics: Record<string, CompareMetric>;
  response_metrics: Record<string, CompareMetric>;
  movement_metrics: Record<string, CompareMetric>;
  series: Record<string, ComparePoint[]>;
}

export type ComparisonMode = "off" | "previous" | "custom";

interface CompareRangeParams {
  preset: string;
  start?: string;
  end?: string;
}

export type CompareParams = CompareRangeParams & (
  | {
    comparison: Exclude<ComparisonMode, "custom">;
    comparison_start?: never;
    comparison_end?: never;
  }
  | {
    comparison: "custom";
    comparison_start: string;
    comparison_end: string;
  }
);

// Transient statuses worth a retry: server waking / restarting / behind a proxy.
const RETRYABLE_STATUS = new Set([502, 503, 504]);
// Cold-start (Render spin-up) can take 30–50s; give GETs room, keep mutations tight.
const GET_TIMEOUT_MS = 45_000;
const MUTATION_TIMEOUT_MS = 15_000;
/** A Playground reply runs the book search, its judge and the reply model one after another (~8s, more
 * when Google is slow), so it gets its own wait. Never retried, so a late answer can't be sent twice. */
const PLAYGROUND_REPLY_TIMEOUT_MS = 60_000;
const RETRY_DELAYS_MS = [2_000, 6_000, 15_000];

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// Marks failures safe to retry (network/timeout/transient status) vs. real errors.
class RetryableError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "RetryableError";
  }
}

async function apiFetchOnce<T>(path: string, opts: RequestInit, timeoutMs: number): Promise<T> {
  const authHeaders = await getAuthHeaders();
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${API_URL}${path}`, {
      ...opts,
      signal: controller.signal,
      headers: {
        "Content-Type": "application/json",
        ...authHeaders,
        ...(opts.headers as Record<string, string> ?? {}),
      },
    });
    if (!res.ok) {
      if (res.status === 401 && typeof window !== "undefined") {
        window.location.href = "/login";
      }
      // The overview is a read-only dashboard aggregate. A transient database
      // failure can surface as 500 while the service is recovering, so retry it
      // the same way as gateway failures before showing an error state.
      if (RETRYABLE_STATUS.has(res.status) || (res.status === 500 && path === "/api/v1/analytics/overview")) {
        throw new RetryableError(`Server unavailable (${res.status})`);
      }
      const err = await res.json().catch(() => ({ detail: "Request failed" }));
      const error = new Error(errorDetailText(err.detail, "Request failed")) as Error & { status?: number; detail?: unknown };
      error.status = res.status;
      // Raw body detail, so forms can place a 422's per-field messages (loc) next to the field.
      error.detail = err.detail;
      throw error;
    }
    return res.json();
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw new RetryableError("Request timed out — server took too long to respond");
    }
    // Safari says "Load failed", Chrome says "Failed to fetch", Firefox says "NetworkError…"
    // Any TypeError from fetch() is a network-layer failure — always retryable.
    if (err instanceof TypeError) {
      throw new RetryableError("Cannot reach server — it may be restarting.");
    }
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

/**
 * Text for an error body's `detail`. FastAPI sends a string for most errors, but a list of
 * { msg, loc, ... } items for a 422 validation failure; those are joined with "; ".
 */
export function errorDetailText(detail: unknown, fallback: string): string {
  if (typeof detail === "string") return detail || fallback;
  if (Array.isArray(detail)) {
    const msgs = detail
      .map((d) => (typeof d === "string" ? d : d && typeof d === "object" && typeof (d as { msg?: unknown }).msg === "string" ? (d as { msg: string }).msg : ""))
      .filter(Boolean);
    return msgs.length ? msgs.join("; ") : fallback;
  }
  // {code, message} details (e.g. template_ai_off): the plain message is for the person.
  if (detail && typeof detail === "object" && typeof (detail as { message?: unknown }).message === "string") {
    return (detail as { message: string }).message || fallback;
  }
  return fallback;
}

/** GET a CSV and save it as `fileName`. */
async function downloadCsv(path: string, fileName: string): Promise<void> {
  const headers = await getAuthHeaders();
  const res = await fetch(`${API_URL}${path}`, { headers });
  if (!res.ok) {
    const err = await res.json().catch(() => null);
    throw new Error(typeof err?.detail === "string" ? err.detail : `Download failed: ${res.status}`);
  }
  const url = window.URL.createObjectURL(await res.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = fileName;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.URL.revokeObjectURL(url);
}

export async function apiFetch<T>(path: string, opts: RequestInit = {}, timeoutOverrideMs?: number): Promise<T> {
  const method = (opts.method ?? "GET").toUpperCase();
  // Only idempotent reads are retried — retrying a POST/PATCH/DELETE could
  // double-send a broadcast/message/assignment if the first reached the server.
  const idempotent = method === "GET" || method === "HEAD";
  const timeoutMs = timeoutOverrideMs ?? (idempotent ? GET_TIMEOUT_MS : MUTATION_TIMEOUT_MS);
  const maxAttempts = idempotent ? RETRY_DELAYS_MS.length + 1 : 1;

  let lastErr: unknown;
  for (let attempt = 0; attempt < maxAttempts; attempt++) {
    try {
      return await apiFetchOnce<T>(path, opts, timeoutMs);
    } catch (err) {
      lastErr = err;
      if (!(err instanceof RetryableError) || attempt === maxAttempts - 1) break;
      await delay(RETRY_DELAYS_MS[attempt]);
    }
  }
  if (lastErr instanceof RetryableError) {
    throw new Error(
      lastErr.message.includes("timed out")
        ? lastErr.message
        : "Cannot reach server — it may be restarting. Try again in 30 seconds.",
    );
  }
  throw lastErr;
}

export interface AppNotification {
  id: string;
  type: string;
  title: string;
  message: string;
  is_read: boolean;
  created_at: string;
}

export interface PoolItem {
  kind: "handover";
  id: string;
  lead_id: string;
  lead_name: string | null;
  reason: string | null;
  created_at: string;
}

export type NotificationConfig = {
  push_enabled: boolean;
  events: Record<string, boolean>;
  claimable_threshold_minutes: number;
  claimable_audience: "telecallers_and_admin" | "telecallers_only" | "admin_only" | "specific";
  claimable_caller_ids: string[];
  quiet_hours: { enabled: boolean; start_hour: number; end_hour: number };
  /** Daily "chats waiting for a person" reminder: India hour 6..23, null = Off. Missing (older server) = 10. */
  handover_reminder_hour?: number | null;
  whatsapp_notifications: {
    enabled: boolean;
    recipient_phones: string[];
    template_id: string | null;
    target_segments: string[];
    delay_minutes?: number;
  };
  /** Fired when a chat handover is created, not when a segment changes. */
  whatsapp_escalation_notifications: {
    enabled: boolean;
    recipient_phones: string[];
    template_id: string | null;
    target_segments: string[];
    delay_minutes?: number;
  };
};

export interface TimelineEvent {
  type: "status" | "call";
  id: string;
  status?: string;
  outcome?: string;
  manual_status?: string | null;
  started_at: string;
  ended_at?: string | null;
  duration_seconds: number | null;
  lead_name?: string;
  lead_phone?: string;
}

export interface AssignmentLogEntry {
  id: string;
  lead_id: string | null;
  lead_name: string | null;
  lead_phone: string | null;
  lead_username?: string | null;
  lead_wa_user_id?: string | null;
  segment: string | null;
  event_type: "assigned" | "reassigned";
  caller_id: string | null;
  caller_name: string | null;
  prev_caller_name: string | null;
  reason: string | null;
  method: string | null;
  score: number | null;
  matched_segments: string[] | null;
  created_at: string;
}

export interface AssignmentLogSummary {
  assigned_today: number;
  by_caller: Record<string, { caller_name: string; count: number } | number>;
  by_segment: Record<string, number>;
}

export type IntakeStatus = "awaiting_payment" | "paid" | "resolved" | "cancelled";

// ---- Deals (docs/superpowers/specs/2026-09-25-deals-crm-design.md) ----
export type DealStage = "quoted" | "awaiting_payment" | "won" | "lost";
export type DealSource = "whatsapp" | "form" | "call" | "walk_in" | "manual" | "indiamart" | "justdial";
export type PaymentMethod = "razorpay" | "cash" | "upi" | "card" | "bank_transfer" | "other";
export type DealAttention = "unpaid_3d" | "link_expiring" | "refund";
export type DealSort = "created_at" | "total_paise" | "deal_number";

export interface DealFilters {
  stage?: DealStage;
  source?: DealSource[];
  q?: string;
  created_from?: string;
  created_to?: string;
  min_rupees?: number;
  max_rupees?: number;
  payment_method?: PaymentMethod[];
  product?: string[];
  attention?: DealAttention[];
}

export interface DealStageTotal {
  count: number;
  total_paise: number;
}

export interface DealSummaryStats {
  stages: Record<DealStage, DealStageTotal>;
  unpaid_3d: DealStageTotal;
  products: string[];
}

export interface DealListPage {
  data: DealSummary[];
  total: number;
  page: number;
  limit: number;
}

export interface DealItem {
  id: string;
  catalog_item_id: string | null;
  name: string;
  qty: number;
  unit_price_paise: number;
  gst_rate: number | null;
  line_total_paise: number;
}

export interface DealSummary {
  id: string;
  deal_number: number;
  deal_label: string;
  stage: DealStage;
  source: DealSource;
  total_paise: number;
  payment_method: PaymentMethod | null;
  payment_link: string | null;
  created_at: string;
  won_at: string | null;
  lost_at: string | null;
  lost_reason: string | null;
  lead: { id: string; name: string | null; phone: string | null; wa_username?: string | null; wa_user_id?: string | null };
  item_summary: string;
  item_count: number;
  // Optional: the board API may not send these yet; a missing field just hides its tag.
  last_activity_at?: string | null;
  link_expires_at?: string | null;
  refund_needed?: boolean | null;
}

export interface Deal extends DealSummary {
  items: DealItem[];
  notes: string | null;
  link_expires_at: string | null;
  razorpay_payment_id: string | null;
  intake_session_id: string | null;
  intake_answers: Record<string, unknown> | null;
}

export interface NewDealLine {
  catalog_item_id?: string;
  name: string;
  qty: number;
  unit_price_paise?: number;
}

export interface NewDealPayload {
  lead_id?: string;
  phone?: string;
  name?: string;
  items: NewDealLine[];
  source: "call" | "walk_in" | "manual";
  stage: "won" | "awaiting_payment" | "quoted";
  payment_method?: PaymentMethod;
  notes?: string;
}

export interface StockWarning {
  catalog_item_id: string;
  name: string;
  available: number | null;
}

export interface DealMutationResult {
  deal: Deal;
  payment_link?: string | null;
  message_sent?: boolean;
  stock_warnings: StockWarning[];
  /** Only on Record payment with the GST invoice switch on. */
  invoice?: { sent: boolean; reason: string | null } | null;
}

export interface DealStats {
  month: string;
  won_count: number;
  won_total_paise: number;
  lost_count: number;
  open_count: number;
  open_total_paise: number;
  by_source: Partial<Record<DealSource, { count: number; total_paise: number }>>;
  /** Only days with a sale; the Insights tab fills in the empty days itself. */
  by_day: {
    date: string;
    total_paise: number;
    count: number;
    by_source: Partial<Record<DealSource, { count: number; total_paise: number }>>;
  }[];
  top_items: { name: string; qty: number; total_paise: number }[];
  low_stock: { id: string; name: string; stock_quantity: number; held_quantity: number }[];
}

export interface BusinessProfile {
  legal_name: string;
  address: string;
  city: string;
  state: string;
  pincode: string;
  gstin: string;
  email: string;
  phone: string;
  prices_include_gst: boolean;
}

/** Shop & godown (backend services/stock_places.py). */
export type StockPlaceKind = "shop" | "godown" | "other";
export interface StockPlace {
  id?: string;
  name: string;
  kind: StockPlaceKind;
  bills_from: boolean;
  online_from: boolean;
  ready_note: string | null;
  archived?: boolean;
}
export interface StockPlaceCard extends StockPlace {
  id: string;
  pieces: number;
  value_paise: number;
}
export interface StockMoveSuggestion {
  from_place_id: string;
  to_place_id: string;
  quantity: number;
}
export interface StockPlaceLine {
  key: string;
  item_id: string;
  variant_id: string | null;
  name: string;
  label: string;
  price_paise: number | null;
  by_place: Record<string, number>;
  sold: number;
  suggestion: StockMoveSuggestion | null;
}
export interface StockMove {
  id: string;
  from_place_id: string;
  to_place_id: string;
  status: "on_the_way" | "received" | "cancelled";
  note: string | null;
  sent_by_name: string | null;
  done_by_name: string | null;
  created_at: string;
  done_at: string | null;
  pieces: number;
  lines: { name: string; quantity: number }[];
}
export interface StockOverview {
  places: StockPlaceCard[];
  lines: StockPlaceLine[];
  moves: StockMove[];
  on_the_way: { pieces: number; moves: number };
  suggested: number;
  sold_days: number;
}
export interface StockMoveLineInput {
  item_id: string;
  variant_id: string | null;
  quantity: number;
}

export interface StockMovement {
  id: string;
  catalog_item_id: string;
  delta: number;
  quantity_after: number;
  reason: "sale" | "restock" | "adjustment" | "return" | "transfer" | "count" | "write_off";
  deal_id: string | null;
  note: string | null;
  created_at: string;
  /** A photo of the damaged pieces, when one was attached. */
  photo_url?: string | null;
}

export interface IntakeField {
  key: string;
  label: string;
  type: "text" | "date" | "choice";
}

export interface IntakeSession {
  id: string;
  lead_id: string;
  status: IntakeStatus;
  collected_data: Record<string, string>;
  field_schema: IntakeField[] | null;
  amount_paise: number | null;
  amount_mismatch: boolean;
  package_key: string | null;
  package_name: string | null;
  package_amount_paise: number | null;
  gst_percent?: number | null;
  gst_amount_paise?: number | null;
  payment_link: string | null;
  paid_at: string | null;
  created_at: string;
  leads: { name: string | null; phone: string | null } | null;
  /** The deal this form session became ("D-0014"), or null while it's still a form only. */
  deal_label?: string | null;
  /** Present only for a client connected to AstroTamil: did the paid question reach it? */
  astro?: { sent: boolean; question_id: number | null; horoscope_id: string | null };
}

export interface IntakeStats {
  totals: {
    messages: number;
    answered: number;
    pending: number;
    awaiting_payment: number;
    revenue_inr: number;
  };
  daily: { date: string; count: number }[];
}

export interface IntakePage {
  data: IntakeSession[];
  next_cursor: string | null;
  /** True only for a client with the AstroTamil connection; it unlocks the Resolved view. */
  astro_connected?: boolean;
}

export interface VerticalStarter {
  key: string;
  label: string;
  business_description: string;
}

export interface InterviewQuestion {
  id: string;
  question: string;
}

// Only the business description. How the assistant behaves comes from the
// platform-wide master prompt, which onboarding never writes.
export interface InterviewDraft {
  business_description: string;
}

export interface AskAnalyticsResult {
  answer: string;
  data: Record<string, unknown> | null;
  source: string | null;
}

/** Query params for every deals filter except stage, which only the list takes. */
function dealFilterParams(filters: Omit<DealFilters, "stage">): URLSearchParams {
  const search = new URLSearchParams();
  const lists = { source: filters.source, payment_method: filters.payment_method, product: filters.product, attention: filters.attention };
  for (const [key, values] of Object.entries(lists)) {
    if (values && values.length > 0) search.set(key, values.join(","));
  }
  if (filters.q) search.set("q", filters.q);
  if (filters.created_from) search.set("created_from", filters.created_from);
  if (filters.created_to) search.set("created_to", filters.created_to);
  if (filters.min_rupees != null) search.set("min_rupees", String(filters.min_rupees));
  if (filters.max_rupees != null) search.set("max_rupees", String(filters.max_rupees));
  return search;
}

// ---- SMS (Bulk9 client) — contract: docs/plans/2026-10-30-sms-api-contract.md ----
export interface SmsStatus {
  enabled: boolean;
  connected: boolean;
  support_contact: string | null;
  templates_ready: boolean;
}
export type SmsDltStatus = "approved" | "submitted";
export interface SmsDltEntity { entity_id: string; entity_name: string | null; status: SmsDltStatus; at: string | null }
export interface SmsDltSender extends SmsSender { status: SmsDltStatus; at: string | null }
/** DLT Manager. `error` is set (HTTP 200) when Bulk9 couldn't be read; submitted rows still show. */
export interface SmsDltList { entities: SmsDltEntity[]; senders: SmsDltSender[]; error: string | null }
export type SmsCreditStatus = "open" | "done" | "cancelled";
export interface SmsCreditRequest {
  id: string;
  amount: number;
  note: string | null;
  status: SmsCreditStatus;
  created_at: string;
  done_at: string | null;
}
export interface SmsBalance {
  sms_count: number;
  /** The client's own ₹ wallet at the rate their account manager set; null when Bulk9 didn't say. */
  wallet: number | null;
}
export type SmsWalletKind = "topup" | "outside_usage" | "campaign";
export interface SmsWalletItem {
  kind: SmsWalletKind;
  /** Signed: positive for a top-up, negative for usage. */
  sms: number;
  amount: number | null;
  label: string;
  campaign_id: string | null;
  at: string;
  balance_after: number | null;
}
export interface SmsWalletHistory { items: SmsWalletItem[]; checked_at: string | null }
export interface SmsSender { sender_id: string; entity_id: string; entity_name: string | null }
export type SmsTemplateType = "service" | "promotional";
export interface SmsTemplate {
  id: string;
  message_id: string | null;
  dlt_template_id: string | null;
  sender_id: string;
  entity_id: string | null;
  entity_name: string | null;
  message: string;
  var_count: number;
  /** DLT's category; "unclassified" = Bulk9 didn't say (shown as "Set by DLT", still sendable). */
  template_type: SmsTemplateType | "unclassified";
  status: "ready" | "submitted";
  last_synced_at: string | null;
}
/** One Indian day of the Delivery Reports chart. waiting = handed to the operator, no receipt yet. */
export interface SmsReportDay { day: string; delivered: number; failed: number; waiting: number; otp: number }
/** One Indian day of the whole SMS account in the operator's own words; null = it didn't answer for that day. */
export interface SmsAccountDay { day: string; bulk9: Record<string, unknown> | null }
/** Why SMS the client's own app sent failed, in the operator's words; partial = not every SMS could be read. */
export interface SmsAppFailures { reasons: { reason: string; count: number; last_at: string | null }[]; partial: boolean }
export interface SmsReportSummary {
  anril: Record<string, number>;
  /** Handed to the operator at night and still held by the TRAI 9 PM–10 AM rule. */
  held?: number;
  /** Anril SMS the operator accepted (they have its request id); absent on an older backend. */
  at_operator?: number;
  /** Night-held Anril SMS per Indian day they were handed over; the operator may not list them until 10 AM. */
  held_days?: Record<string, number>;
  daily?: SmsReportDay[];
  bulk9: Record<string, unknown> | null;
  error: string | null;
}
export interface SmsTemplateList { templates: SmsTemplate[]; last_synced_at: string | null; error: string | null }
/** "typed" = a value typed next to each number (the Type numbers table), so `value` stays "". */
export type SmsVarSource = { source: "field"; value: string } | { source: "text"; value: string } | { source: "typed"; value: "" };
export interface SmsPreviewExcluded { lead_id?: string | null; name: string | null; phone: string | null; reason: string }
export interface SmsPreviewSample { lead_id?: string | null; name: string | null; content: string; segments: number; unicode: boolean }
export interface SmsPreview {
  total_segments: number;
  eligible_count: number;
  excluded: SmsPreviewExcluded[];
  /** Full count when `excluded` is capped at its first 1,000. */
  excluded_total?: number;
  samples: SmsPreviewSample[];
  estimated: boolean;
  rate_per_sms: number | null;
  estimated_amount: number | null;
}
export type SmsCampaignStatus = "preparing" | "scheduled" | "sending" | "completed" | "cancelled";
export type SmsMessageStatus =
  | "queued" | "sending" | "submitted" | "delivered" | "failed" | "unknown" | "skipped" | "cancelled";
export interface SmsCampaign {
  id: string;
  name: string;
  template_text: string;
  sender_id: string;
  /** "unknown": DLT's category wasn't reported (Type my own, or a template Bulk9 didn't label). */
  template_type: SmsTemplateType | "unknown";
  status: SmsCampaignStatus;
  kind?: "template" | "manual";
  source?: SmsRecipientSource;
  /** Why a contacts campaign could not be built; shown to the client as-is. */
  build_error?: string | null;
  send_at: string | null;
  created_at: string;
  completed_at: string | null;
  counts: Record<SmsMessageStatus, number>;
  total: number;
  sms_used: number;
  amount_debited: number | null;
}
export interface SmsMessage {
  id: string;
  campaign_id: string | null;
  lead_id: string | null;
  lead_name: string | null;
  phone: string;
  content: string;
  status: SmsMessageStatus;
  failure_reason: string | null;
  sms_count: number | null;
  submitted_at: string | null;
  delivered_at: string | null;
  updated_at: string | null;
}
export interface SmsMessageFilters {
  campaign_id?: string;
  status?: string;
  from?: string;
  to?: string;
  search?: string;
  limit?: number;
  offset?: number;
}
export interface SmsOk { ok: boolean; message?: string }

export type SmsRecipientSource = "leads" | "contacts" | "numbers";
export interface SmsContact {
  id: string;
  phone: string;
  name: string | null;
  fields: Record<string, string>;
  group_ids: string[];
  promo_consent: boolean;
  created_at: string;
}
export interface SmsContactGroup { id: string; name: string; contacts: number; created_at: string }
export interface SmsUploadPreview {
  columns: string[];
  phone_column: string | null;
  name_column: string | null;
  sample: string[][];
  row_count: number;
}
export interface SmsSkippedRow { row: number; value: string; reason: string }
export interface SmsUploadResult {
  inserted: number;
  updated: number;
  skipped_count: number;
  skipped: SmsSkippedRow[];
  group_id: string | null;
}
/** Who a campaign goes to: exactly one of the three id/number lists matches `source`. */
export interface SmsRecipients {
  source: SmsRecipientSource;
  lead_ids?: string[];
  group_ids?: string[];
  numbers?: string[];
  /** Aligned with `numbers`: each row's values, indexed by variable position. */
  typed_values?: string[][];
  consent_confirmed?: boolean;
}
/** "Type my own" (Bulk9 route=dlt_manual): the exact approved text with every variable filled in. */
export interface SmsManualSpec { sender_id: string; entity_id: string; dlt_template_id: string; message: string }
export type SmsCampaignPreviewRequest = SmsRecipients & (
  | { kind?: "template"; template_id: string; variable_map?: SmsVarSource[] }
  | { kind: "manual"; manual: SmsManualSpec; variable_map?: [] }
);
export type SmsCampaignCreateRequest = SmsCampaignPreviewRequest & {
  name: string;
  send_at: string | null;
  idempotency_key: string;
};

async function smsMultipart<T>(path: string, fd: FormData): Promise<T> {
  const headers = await getAuthHeaders();
  const res = await fetch(`${API_URL}${path}`, { method: "POST", body: fd, headers });
  if (!res.ok) {
    if (res.status === 401 && typeof window !== "undefined") window.location.href = "/login";
    const err = await res.json().catch(() => null);
    const error = new Error(errorDetailText(err?.detail, "Upload failed")) as Error & { status?: number };
    error.status = res.status;
    throw error;
  }
  return res.json();
}

function smsMessageQuery(f: SmsMessageFilters): string {
  const qs = new URLSearchParams();
  if (f.campaign_id) qs.set("campaign_id", f.campaign_id);
  if (f.status) qs.set("status", f.status);
  if (f.from) qs.set("from", f.from);
  if (f.to) qs.set("to", f.to);
  if (f.search) qs.set("search", f.search);
  if (f.limit != null) qs.set("limit", String(f.limit));
  if (f.offset != null) qs.set("offset", String(f.offset));
  return qs.toString();
}

// ---- Anril OTP (/api/v1/otp-console) ----
export type OtpMode = "sms" | "whatsapp" | "both" | "sms_then_whatsapp";
export type OtpSettings = {
  default_mode: OtpMode;
  fallback_wait_seconds: number;
  max_per_hour: number;
  expiry_minutes: number;
  code_length: number;
  max_attempts: number;
  sms_sender_id: string | null;
  sms_message_id: string | null;
  wa_template_name: string | null;
  wa_template_language: string | null;
  status_webhook_url: string | null;
  has_webhook_secret: boolean;
};
export type OtpChannel = { ready: boolean; problem: string | null };
export type OtpOverview = {
  settings: OtpSettings;
  channels: { sms: OtpChannel; whatsapp: OtpChannel };
  not_requested_7d: number;
  failed_updates_7d: number;
  limits: Record<"fallback_wait_seconds" | "max_per_hour" | "expiry_minutes" | "code_length" | "max_attempts", [number, number]>;
};
export type OtpView = {
  otp_id: string;
  phone: string;
  mode: OtpMode;
  source: "anril" | "client";
  status: "pending" | "verified" | "expired" | "locked" | "not_requested" | "failed";
  ref: string | null;
  expires_at: string;
  verified_at: string | null;
  sms: { status: "none" | "sent" | "delivered" | "failed"; error: string | null };
  whatsapp: { status: "none" | "sent" | "delivered" | "read" | "failed"; error: string | null };
  whatsapp_backup_sent: boolean;
  not_requested: boolean;
  created_at: string;
};
export type OtpHistoryItem = OtpView & { origin: "dashboard" | "api" | "bot" | "telecaller"; code: string; attempts: number };
export type OtpVerifyResult = { verified: boolean; reason: string | null; message: string | null; attempts_left: number; otp_id: string };
export type OtpKey = { id: string; key_prefix: string; status: "active" | "revoked"; created_at: string; revoked_at: string | null; last_used_at: string | null };
export type OtpHistoryFilters = {
  status?: OtpHistoryItem["status"];
  channel?: "sms" | "whatsapp";
  origin?: OtpHistoryItem["origin"];
  /** Any part of the phone number; only digits are used. */
  q?: string;
};
/** History summary. Rates are 0–1, or null when nothing was sent. verified_rate counts Anril-made codes only. */
export type OtpStats = {
  days: number;
  total: number;
  delivered: number;
  anril_made: number;
  delivered_rate: number | null;
  verified_rate: number | null;
  by_status: Record<OtpHistoryItem["status"], number>;
  sms: { sent: number; delivered: number; failed: number };
  whatsapp: { sent: number; delivered: number; read: number; failed: number };
  whatsapp_backups: number;
  daily: { day: string; sent: number; verified: number }[];
};

// ── Home (Today) ─────────────────────────────────────────────────────────────
export type HomeBoxKey =
  | "money_in_today"
  | "new_enquiries_today"
  | "hot_waiting"
  | "to_collect"
  | "callbacks_today"
  | "orders_pending"
  | "ads_today"
  | "quotes_open"
  | "won_month"
  | "target_month"
  | "low_stock"
  | "profit_month"
  | "expenses_today"
  | "feedback_week";
export type HomeBox = {
  /** Paise when unit is "paise" (negative = a loss); a plain number when "count"; average stars when "stars"
   *  (null when nobody has answered yet). */
  value: number | null;
  unit: "paise" | "count" | "stars" | string;
  sub?: string | null;
  href: string;
  /** Last 7 IST days, oldest first, last = today. Sent only for boxes that have a real daily count
   *  (new enquiries, follow-ups due, won, and the target box for people who see rupees). Absent = no line. */
  series?: number[] | null;
};
export type HomeHotBar = {
  lead_id: string;
  name: string | null;
  waiting_since: string;
  last_message: string | null;
  phone: string | null;
};
export type HomeWaitingItem = {
  lead_id: string;
  name: string | null;
  segment: "A" | "B" | "C" | "D" | null;
  last_message: string | null;
  waiting_since: string;
};
export type HomeLowStockItem = { item_id: string; name: string; stock: number; low_stock_at: number | null };
/** One answered feedback row on the Today's feedback list. */
export type HomeFeedbackItem = { id: string; lead_id: string; name: string | null; stars: number; reason: string | null };
export type HomeToday = {
  /** Boxes this person may see and this client uses, in priority order. */
  available: HomeBoxKey[];
  /** First 6 of available. */
  defaults: HomeBoxKey[];
  boxes: Partial<Record<HomeBoxKey, HomeBox>>;
  hot_bar: HomeHotBar | null;
  waiting: { total: number; items: HomeWaitingItem[] } | null;
  low_stock: { total: number; items: HomeLowStockItem[] } | null;
  /** Sent only to people who may see Feedback while it is switched on for the client. */
  todays_feedback?: { total: number; items: HomeFeedbackItem[] } | null;
};
export type HomeListKey = "waiting" | "low_stock" | "todays_bookings" | "todays_feedback";
export type HomeLayout = {
  boxes: HomeBoxKey[] | null;
  lists: Record<HomeListKey, boolean> | null;
  is_custom: boolean;
};
export type HomeLayoutSave = { boxes: HomeBoxKey[]; lists: Record<HomeListKey, boolean> };

export type TeachKind = "answer" | "word" | "liked";
export interface TeachItem {
  id: string;
  kind: TeachKind;
  prompt: string;
  reply: string;
  source: "manual" | "chat" | "couldnt_answer";
  times_taught: number;
  /** Business this answer belongs to (null = Shared). Absent until migration 369 is live. */
  business_line_id?: string | null;
  /** The chat message this was saved from (kind "liked" saved with the 👍 in Chats). */
  message_id?: string | null;
  created_at: string;
  updated_at: string;
}

export type LeadDetailField = {
  key: string;
  label: string;
  value: string;
  by: "ai" | "staff" | "form";
  name: string | null;
  at: string | null;
};
export type LeadDetails = {
  fields: LeadDetailField[];
  addable: { key: string; label: string }[];
};
export interface TeachOffer {
  id: string;
  title: string;
  details: string | null;
  starts_on: string;
  ends_on: string;
  source: "manual" | "reach";
  status: "live" | "upcoming" | "ended";
  /** Business this offer belongs to (null = Shared). Absent until migration 369 is live. */
  business_line_id?: string | null;
}
export interface TeachOfferInput {
  title: string;
  details?: string | null;
  starts_on?: string | null;
  ends_on: string | null;
  business_line_id?: string | null;
}

export interface TemplateTranslateParts {
  header: string;
  body: string;
  footer: string;
  buttons: { type: string | null; text: string; value: string | null }[];
}

// Operator Console: a client's Staff Attendance switch. `blocked` says why a number can't be picked.
export interface OperatorStaffAttendance {
  enabled: boolean;
  phone_number_id: string | null;
  /** The server can reach the attendance tables. */
  ready: boolean;
  /** The client's company was made before (switched on once). */
  made_before: boolean;
  numbers: { phone_number_id: string; number: string | null; display_name: string | null; blocked: string | null }[];
}

// Operator Console: a client's Bulk Calls switch, this month's usage and Anril AI meter.
export interface OperatorBulkCallsSettings {
  enabled: boolean;
  caller_id: string | null;
  monthly_answered_cap: number;
  ai_enabled: boolean;
  ai_monthly_minutes_cap: number;
}
export interface OperatorAiMeter {
  calls: number;
  minutes: number;
  provider_rupees: number;
  line_rupees: number;
  outcomes: { interested: number; not_interested: number; handed_over: number; order_notes: number; failed: number };
  quality: { reply_ms_avg: number | null; reply_ms_max: number | null; interruptions: number; cut_off: number };
}
export interface OperatorBulkCalls extends OperatorBulkCallsSettings {
  tenant_id: string;
  usage: { answered: number; rupees: number };
  ai_meter: OperatorAiMeter;
}

export const api = {
  otp: {
    overview: () => apiFetch<OtpOverview>("/api/v1/otp-console/overview"),
    saveSettings: (patch: Partial<Omit<OtpSettings, "has_webhook_secret">>) =>
      apiFetch<{ settings: OtpSettings }>("/api/v1/otp-console/settings", { method: "PUT", body: JSON.stringify(patch) }),
    rotateWebhookSecret: () => apiFetch<{ secret: string }>("/api/v1/otp-console/webhook-secret", { method: "POST" }),
    testWebhook: () => apiFetch<{ ok: boolean; error: string | null }>("/api/v1/otp-console/webhook-test", { method: "POST" }),
    send: (data: { phone: string; mode?: OtpMode; code?: string }) =>
      apiFetch<OtpView>("/api/v1/otp-console/send", { method: "POST", body: JSON.stringify(data) }),
    verify: (data: { otp_id: string; code: string }) =>
      apiFetch<OtpVerifyResult>("/api/v1/otp-console/verify", { method: "POST", body: JSON.stringify(data) }),
    history: (params: { before?: string; limit?: number } & OtpHistoryFilters = {}) => {
      const qs = new URLSearchParams();
      if (params.before) qs.set("before", params.before);
      if (params.limit != null) qs.set("limit", String(params.limit));
      if (params.status) qs.set("status", params.status);
      if (params.channel) qs.set("channel", params.channel);
      if (params.origin) qs.set("origin", params.origin);
      if (params.q?.trim()) qs.set("q", params.q.trim());
      const q = qs.toString();
      return apiFetch<{ items: OtpHistoryItem[] }>(`/api/v1/otp-console/history${q ? `?${q}` : ""}`);
    },
    stats: (days: 7 | 30 | 90 = 7) => apiFetch<OtpStats>(`/api/v1/otp-console/stats?days=${days}`),
    historyItem: (id: string) =>
      apiFetch<{
        item: OtpHistoryItem;
        updates: { event: string; status: string; attempts: number; last_error: string | null; created_at: string; delivered_at: string | null }[];
      }>(`/api/v1/otp-console/history/${encodeURIComponent(id)}`),
    smsTemplates: () =>
      apiFetch<{ templates: { sender_id: string; message_id: string; message: string }[]; problem: string | null }>(
        "/api/v1/otp-console/sms-templates",
      ),
    whatsappTemplates: () =>
      apiFetch<{ templates: { name: string; language: string; status: string; body: string | null }[]; problem: string | null }>(
        "/api/v1/otp-console/whatsapp-templates",
      ),
    keys: () => apiFetch<{ keys: OtpKey[] }>("/api/v1/otp-console/keys"),
    createKey: () =>
      apiFetch<{ id: string; key: string; key_prefix: string; created_at: string }>("/api/v1/otp-console/keys", { method: "POST" }),
    revokeKey: (id: string) =>
      apiFetch<{ ok: boolean }>(`/api/v1/otp-console/keys/${encodeURIComponent(id)}`, { method: "DELETE" }),
  },
  sms: {
    status: () => apiFetch<SmsStatus>("/api/v1/sms/status"),
    balance: () => apiFetch<SmsBalance>("/api/v1/sms/balance"),
    walletHistory: (limit = 100) => apiFetch<SmsWalletHistory>(`/api/v1/sms/wallet/history?limit=${limit}`),
    senders: () => apiFetch<{ senders: SmsSender[] }>("/api/v1/sms/senders"),
    templates: () => apiFetch<SmsTemplateList>("/api/v1/sms/templates"),
    refreshTemplates: () => apiFetch<SmsTemplateList>("/api/v1/sms/templates/refresh", { method: "POST" }),
    addEntity: (data: { entity_name: string; entity_id: string }) =>
      apiFetch<SmsOk>("/api/v1/sms/dlt/entity", { method: "POST", body: JSON.stringify(data) }),
    addSender: (data: { entity_id: string; sender_id: string }) =>
      apiFetch<SmsOk>("/api/v1/sms/dlt/sender", { method: "POST", body: JSON.stringify(data) }),
    addSenderExcel: (data: { entity_id: string; file: File }) => {
      const fd = new FormData();
      fd.append("entity_id", data.entity_id);
      fd.append("file", data.file);
      return smsMultipart<SmsOk>("/api/v1/sms/dlt/sender-excel", fd);
    },
    addTemplate: (data: {
      entity_id: string;
      sender_ids: string[];
      dlt_template_id: string;
      message_text: string;
      template_type: SmsTemplateType;
    }) => apiFetch<SmsOk>("/api/v1/sms/dlt/template", { method: "POST", body: JSON.stringify(data) }),
    addTemplateExcel: (data: { entity_id: string; file: File }) => {
      const fd = new FormData();
      fd.append("entity_id", data.entity_id);
      fd.append("file", data.file);
      return smsMultipart<SmsOk>("/api/v1/sms/dlt/template-excel", fd);
    },
    campaignFields: (source: SmsRecipientSource = "leads", groupIds: string[] = []) => {
      const qs = new URLSearchParams();
      if (source !== "leads") qs.set("source", source);
      if (source === "contacts" && groupIds.length > 0) qs.set("group_ids", groupIds.join(","));
      const q = qs.toString();
      return apiFetch<{ fields: { key: string; label: string }[] }>(`/api/v1/sms/campaigns/fields${q ? `?${q}` : ""}`);
    },
    previewCampaign: (data: SmsCampaignPreviewRequest) =>
      apiFetch<SmsPreview>("/api/v1/sms/campaigns/preview", { method: "POST", body: JSON.stringify(data) }),
    createCampaign: (data: SmsCampaignCreateRequest) =>
      apiFetch<SmsCampaign>("/api/v1/sms/campaigns", { method: "POST", body: JSON.stringify(data) }),
    campaigns: (limit = 50, offset = 0) =>
      apiFetch<{ campaigns: SmsCampaign[] }>(`/api/v1/sms/campaigns?limit=${limit}&offset=${offset}`),
    campaign: (id: string) => apiFetch<SmsCampaign>(`/api/v1/sms/campaigns/${encodeURIComponent(id)}`),
    cancelCampaign: (id: string) =>
      apiFetch<SmsCampaign>(`/api/v1/sms/campaigns/${encodeURIComponent(id)}/cancel`, { method: "POST" }),
    rescheduleCampaign: (id: string, send_at: string) =>
      apiFetch<SmsCampaign>(`/api/v1/sms/campaigns/${encodeURIComponent(id)}/reschedule`, {
        method: "POST",
        body: JSON.stringify({ send_at }),
      }),
    deleteCampaign: (id: string) =>
      apiFetch<SmsOk>(`/api/v1/sms/campaigns/${encodeURIComponent(id)}`, { method: "DELETE" }),
    messages: (filters: SmsMessageFilters = {}) =>
      apiFetch<{ messages: SmsMessage[]; total: number }>(`/api/v1/sms/messages?${smsMessageQuery(filters)}`),
    exportMessagesCsv: async (filters: SmsMessageFilters = {}) => {
      // The export covers every matching row, so paging fields are dropped.
      const rest: SmsMessageFilters = { ...filters, limit: undefined, offset: undefined };
      const headers = await getAuthHeaders();
      const res = await fetch(`${API_URL}/api/v1/sms/messages/export.csv?${smsMessageQuery(rest)}`, { headers });
      if (!res.ok) {
        const err = await res.json().catch(() => null);
        throw new Error(typeof err?.detail === "string" ? err.detail : `Export failed: ${res.status}`);
      }
      const blob = await res.blob();
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "sms_messages.csv";
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
    },
    reportSummary: (from: string, to: string) =>
      apiFetch<SmsReportSummary>(
        `/api/v1/sms/reports/summary?from=${from}&to=${to}`,
      ),
    reportAppFailures: (from: string, to: string) => apiFetch<SmsAppFailures>(`/api/v1/sms/reports/app-failures?from=${from}&to=${to}`),
    reportDaily: (from: string, to: string) => apiFetch<{ days: SmsAccountDay[] }>(`/api/v1/sms/reports/daily?from=${from}&to=${to}`),
    reportLogs: (from: string, to: string, page = 1, limit = 25) =>
      apiFetch<{ logs: Record<string, unknown>[]; page: number; error: string | null }>(
        `/api/v1/sms/reports/logs?from=${from}&to=${to}&page=${page}&limit=${limit}`,
      ),
    developerKey: () => apiFetch<{ api_key: string }>("/api/v1/sms/developer/key"),
    contacts: (params: { search?: string; group_id?: string; limit?: number; offset?: number } = {}) => {
      const qs = new URLSearchParams();
      if (params.search) qs.set("search", params.search);
      if (params.group_id) qs.set("group_id", params.group_id);
      qs.set("limit", String(params.limit ?? 50));
      qs.set("offset", String(params.offset ?? 0));
      return apiFetch<{ items: SmsContact[]; total: number }>(`/api/v1/sms/contacts?${qs}`);
    },
    addContact: (data: { phone: string; name?: string; group_id?: string; consent: boolean }) =>
      apiFetch<SmsContact>("/api/v1/sms/contacts", { method: "POST", body: JSON.stringify(data) }),
    pasteContacts: (data: { text: string; group_id?: string; consent: boolean }) =>
      apiFetch<SmsUploadResult>("/api/v1/sms/contacts/paste", { method: "POST", body: JSON.stringify(data) }),
    previewContactUpload: (file: File) => {
      const fd = new FormData();
      fd.append("file", file);
      return smsMultipart<SmsUploadPreview>("/api/v1/sms/contacts/upload/preview", fd);
    },
    uploadContacts: (data: {
      file: File;
      group_id?: string;
      group_name?: string;
      phone_column?: string;
      name_column?: string;
      consent: boolean;
    }) => {
      const fd = new FormData();
      fd.append("file", data.file);
      if (data.group_id) fd.append("group_id", data.group_id);
      else if (data.group_name) fd.append("group_name", data.group_name);
      if (data.phone_column) fd.append("phone_column", data.phone_column);
      if (data.name_column) fd.append("name_column", data.name_column);
      fd.append("consent", data.consent ? "true" : "false");
      return smsMultipart<SmsUploadResult>("/api/v1/sms/contacts/upload", fd);
    },
    deleteContacts: (ids: string[]) =>
      apiFetch<{ deleted: number }>("/api/v1/sms/contacts/delete", { method: "POST", body: JSON.stringify({ ids }) }),
    addContactsToGroup: (groupId: string, ids: string[]) =>
      apiFetch<{ changed: number }>(`/api/v1/sms/contacts/groups/${encodeURIComponent(groupId)}/add`, {
        method: "POST",
        body: JSON.stringify({ ids }),
      }),
    removeContactsFromGroup: (groupId: string, ids: string[]) =>
      apiFetch<{ changed: number }>(`/api/v1/sms/contacts/groups/${encodeURIComponent(groupId)}/remove`, {
        method: "POST",
        body: JSON.stringify({ ids }),
      }),
    contactGroups: () => apiFetch<{ groups: SmsContactGroup[] }>("/api/v1/sms/contact-groups"),
    createContactGroup: (name: string) =>
      apiFetch<SmsContactGroup>("/api/v1/sms/contact-groups", { method: "POST", body: JSON.stringify({ name }) }),
    renameContactGroup: (id: string, name: string) =>
      apiFetch<SmsContactGroup>(`/api/v1/sms/contact-groups/${encodeURIComponent(id)}`, {
        method: "PATCH",
        body: JSON.stringify({ name }),
      }),
    deleteContactGroup: (id: string, withContacts: boolean) =>
      apiFetch<{ deleted_contacts: number }>(
        `/api/v1/sms/contact-groups/${encodeURIComponent(id)}?with_contacts=${withContacts ? "true" : "false"}`,
        { method: "DELETE" },
      ),
    dltList: () => apiFetch<SmsDltList>("/api/v1/sms/dlt/entities"),
    creditRequests: () => apiFetch<{ items: SmsCreditRequest[] }>("/api/v1/sms/credit-requests"),
    requestCredit: (data: { amount: number; note?: string }) =>
      apiFetch<SmsCreditRequest>("/api/v1/sms/credit-requests", { method: "POST", body: JSON.stringify(data) }),
    exportGroupCsv: async (groupId: string, groupName: string) => {
      const headers = await getAuthHeaders();
      const res = await fetch(`${API_URL}/api/v1/sms/contact-groups/${encodeURIComponent(groupId)}/export.csv`, { headers });
      if (!res.ok) {
        const err = await res.json().catch(() => null);
        throw new Error(typeof err?.detail === "string" ? err.detail : `Export failed: ${res.status}`);
      }
      const url = window.URL.createObjectURL(await res.blob());
      const a = document.createElement("a");
      a.href = url;
      a.download = `${groupName.replace(/[^A-Za-z0-9 _-]/g, "").trim() || "group"}.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
    },
  },
  scheduledOverview: {
    get: () => apiFetch<ScheduledOverview>("/api/v1/scheduled-overview"),
    bulk: (body: ScheduledBulkRequest) =>
      apiFetch<ScheduledBulkResult>("/api/v1/scheduled-overview/bulk", { method: "POST", body: JSON.stringify(body) }),
    broadcastFile: (id: string) =>
      apiFetch<{ url: string; file_name: string }>(`/api/v1/scheduled-overview/broadcasts/${id}/file`),
  },
  ask: (question: string) =>
    apiFetch<AskAnalyticsResult>("/api/v1/ask", {
      method: "POST",
      body: JSON.stringify({ question }),
    }),
  customerGroups: {
    list: () => apiFetch<CustomerGroup[]>("/api/v1/customer-groups"),
    /** Pass a rule to make a group that fills itself; leave it out for a picked group. */
    create: (name: string, rule?: GroupRule) =>
      apiFetch<CustomerGroup>("/api/v1/customer-groups", {
        method: "POST",
        body: JSON.stringify(rule ? { name, rule } : { name }),
      }),
    updateRule: (id: string, rule: GroupRule) =>
      apiFetch<CustomerGroup>(`/api/v1/customer-groups/${encodeURIComponent(id)}/rule`, {
        method: "PUT",
        body: JSON.stringify({ rule }),
      }),
    rename: (id: string, name: string) =>
      apiFetch<CustomerGroup>(`/api/v1/customer-groups/${encodeURIComponent(id)}`, {
        method: "PATCH",
        body: JSON.stringify({ name }),
      }),
    remove: (id: string) =>
      apiFetchNoContent(`/api/v1/customer-groups/${encodeURIComponent(id)}`, { method: "DELETE" }),
    addMembers: (id: string, leadIds: string[]) =>
      apiFetch<{ added: number }>(`/api/v1/customer-groups/${encodeURIComponent(id)}/members`, {
        method: "POST",
        body: JSON.stringify({ lead_ids: leadIds }),
      }),
    removeMembers: (id: string, leadIds: string[]) =>
      apiFetch<{ removed: number }>(`/api/v1/customer-groups/${encodeURIComponent(id)}/members`, {
        method: "DELETE",
        body: JSON.stringify({ lead_ids: leadIds }),
      }),
  },
  saidStop: {
    list: () => apiFetch<SaidStopList>("/api/v1/said-stop"),
    add: (leadIds: string[]) =>
      apiFetch<{ added: number }>("/api/v1/said-stop/add", { method: "POST", body: JSON.stringify({ lead_ids: leadIds }) }),
    remove: (leadIds: string[]) =>
      apiFetch<{ removed: number }>("/api/v1/said-stop/remove", { method: "POST", body: JSON.stringify({ lead_ids: leadIds }) }),
  },
  customerProfile: {
    get: (leadId: string) => apiFetch<CustomerProfile>(`/api/v1/customer-profile/${encodeURIComponent(leadId)}`),
  },
  /** Details about the customer shown on the About panel (an empty value clears that detail). */
  leadDetails: {
    get: (leadId: string) => apiFetch<LeadDetails>(`/api/v1/leads/${encodeURIComponent(leadId)}/details`),
    set: (leadId: string, key: string, value: string) =>
      apiFetch<LeadDetails>(`/api/v1/leads/${encodeURIComponent(leadId)}/details`, {
        method: "PATCH",
        body: JSON.stringify({ key, value }),
      }),
  },
  leads: {
    list: async (params?: {
      segment?: string;
      limit?: number;
      skip?: number;
      assigned_to?: string;
      source_filter?: string;
      broadcast_id?: string;
      ad_campaign_id?: string;
      date_from?: string;
      date_to?: string;
      search?: string;
    }) => {
      const qs = new URLSearchParams();
      if (params?.segment) qs.set("segment", params.segment);
      if (params?.search) qs.set("search", params.search);
      if (params?.assigned_to) qs.set("assigned_to", params.assigned_to);
      if (params?.source_filter) qs.set("source_filter", params.source_filter);
      if (params?.broadcast_id) qs.set("broadcast_id", params.broadcast_id);
      if (params?.ad_campaign_id) qs.set("ad_campaign_id", params.ad_campaign_id);
      if (params?.date_from) qs.set("date_from", params.date_from);
      if (params?.date_to) qs.set("date_to", params.date_to);
      if (typeof params?.limit === "number" && Number.isFinite(params.limit)) {
        const normalizedLimit = Math.min(Math.max(Math.trunc(params.limit), 1), MAX_LEADS_LIST_LIMIT);
        qs.set("limit", String(normalizedLimit));
      }
      if (params?.skip) qs.set("skip", String(params.skip));
      const res = await apiFetch<{ data: Lead[] }>(`/api/v1/leads/?${qs}`);
      return res.data || [];
    },
    listPage: async (params: LeadFilters & {
      page?: number;
      limit?: number;
      sort?: "newest" | "oldest" | "urgent";
    }) => {
      const qs = leadFilterQuery(params);
      if (params?.sort) qs.set("sort", params.sort);
      if (typeof params?.page === "number" && Number.isFinite(params.page)) {
        qs.set("page", String(params.page));
      }
      if (typeof params?.limit === "number" && Number.isFinite(params.limit)) {
        const normalizedLimit = Math.min(Math.max(Math.trunc(params.limit), 1), MAX_LEADS_LIST_LIMIT);
        qs.set("limit", String(normalizedLimit));
      }
      const res = await apiFetch<{ data: Lead[]; total: number; page: number; limit: number }>(`/api/v1/leads/?${qs}`);
      return { data: res.data || [], total: res.total ?? 0 };
    },
    get: (id: string) => apiFetch<Lead>(`/api/v1/leads/${id}`),
    update: (id: string, data: Partial<Pick<Lead, "name" | "score" | "segment" | "birthday">>) =>
      apiFetch<Lead>(`/api/v1/leads/${id}`, {
        method: "PATCH",
        body: JSON.stringify(data),
      }),
    convert: (id: string, notes?: string) =>
      apiFetch<Lead>(`/api/v1/leads/${id}/convert`, {
        method: "POST",
        body: JSON.stringify({ notes: notes ?? null }),
      }),
    sendDetailsContext: (leadId: string) =>
      apiFetch<SendDetailsContext>(`/api/v1/leads/${leadId}/send-details`),
    sendDetails: (leadId: string, body: { text: string } | { template_id: string; variables: string[] }) =>
      apiFetch<Message>(`/api/v1/leads/${leadId}/send-details`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
    scheduledTemplates: async (leadId: string) =>
      (await apiFetch<{ items: ScheduledTemplate[] }>(`/api/v1/leads/${leadId}/scheduled-templates`)).items ?? [],
    scheduleTemplate: (
      leadId: string,
      body: { template_id: string; variables: string[]; send_at: string; batch_id?: string; batch_label?: string },
    ) =>
      apiFetch<ScheduledTemplate>(`/api/v1/leads/${leadId}/scheduled-templates`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
    rescheduleTemplate: (id: string, sendAt: string) =>
      apiFetch<ScheduledTemplate>(`/api/v1/leads/scheduled-templates/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ send_at: sendAt }),
      }),
    cancelScheduledTemplate: (id: string) =>
      apiFetch<ScheduledTemplate>(`/api/v1/leads/scheduled-templates/${id}/cancel`, { method: "POST" }),
    restoreScheduledTemplate: (id: string) =>
      apiFetch<ScheduledTemplate>(`/api/v1/leads/scheduled-templates/${id}/restore`, { method: "POST" }),
    composeSchedule: (body: { phone: string; name?: string; template_id: string; variables: string[]; send_at: string }) =>
      apiFetch<ScheduledTemplate & { phone: string }>(`/api/v1/leads/compose/schedule`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
    askLeadNumber: (leadId: string) =>
      apiFetch<{ sent: boolean }>(`/api/v1/leads/${encodeURIComponent(leadId)}/ask-number`, { method: "POST" }),
    toggleAI: (id: string, enabled: boolean) =>
      apiFetch<Lead>(`/api/v1/leads/${id}/ai`, {
        method: "PATCH",
        body: JSON.stringify({ enabled }),
      }),
    /** bulk: the same text to several leads, so the server never uses Meta's late-reply tag for it. */
    sendMessage: (id: string, content: string, bulk = false) =>
      apiFetch<Message>(`/api/v1/leads/${id}/send`, {
        method: "POST",
        body: JSON.stringify(bulk ? { content, bulk } : { content }),
      }),
    sendMedia: async (id: string, file: File, caption?: string): Promise<Message> => {
      const authHeaders = await getAuthHeaders();
      const fd = new FormData();
      fd.append("file", file);
      if (caption) fd.append("caption", caption);
      const res = await fetch(`${API_URL}/api/v1/leads/${id}/send-media`, {
        method: "POST",
        body: fd,
        headers: { ...authHeaders },
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: "Media send failed" }));
        throw new Error(err.detail || "Media send failed");
      }
      return res.json();
    },
    shareProduct: (leadId: string, itemId: string) =>
      apiFetch<Message>(`/api/v1/leads/${leadId}/share-product`, {
        method: "POST",
        body: JSON.stringify({ item_id: itemId }),
      }),
    /** Catalogue items this person is interested in (customer card and page). */
    getInterestedIn: (leadId: string) =>
      apiFetch<{ items: { id: string; name: string }[] }>(`/api/v1/leads/${encodeURIComponent(leadId)}/interested-in`),
    setInterestedIn: (leadId: string, itemIds: string[]) =>
      apiFetch<{ items: { id: string; name: string }[] }>(`/api/v1/leads/${encodeURIComponent(leadId)}/interested-in`, {
        method: "PUT",
        body: JSON.stringify({ item_ids: itemIds }),
      }),
    compose: (phone: string, content: string, name?: string) =>
      apiFetch<{ lead_id: string; sid: string; phone: string }>(`/api/v1/leads/compose`, {
        method: "POST",
        body: JSON.stringify({ phone, content, name }),
      }),
    composeTemplate: (phone: string, templateId: string, variables: string[], name?: string) =>
      apiFetch<{ lead_id: string; sid: string; phone: string }>(`/api/v1/leads/compose`, {
        method: "POST",
        body: JSON.stringify({ phone, template_id: templateId, variables, name }),
      }),
    composeTemplates: async () =>
      (await apiFetch<{ templates: SendDetailsTemplate[] }>(`/api/v1/leads/compose/templates`)).templates ?? [],
    broadcastPreview: (filters: BroadcastFilters) =>
      apiFetch<BroadcastPreview>(`/api/v1/leads/broadcast/preview`, {
        method: "POST",
        body: JSON.stringify(filters),
      }),
    broadcast: (data: BroadcastFilters & { message: string }) =>
      apiFetch<{ total: number; sent: number; failed: number; skipped_window: number }>(
        `/api/v1/leads/broadcast`,
        {
          method: "POST",
          body: JSON.stringify(data),
        }
      ),
    delete: (id: string) =>
      apiFetch<{ success: boolean; message: string }>(`/api/v1/leads/${id}`, {
        method: "DELETE",
      }),
    clearData: (id: string) =>
      apiFetch<{ success: boolean; message: string }>(`/api/v1/leads/${id}/clear-data`, {
        method: "DELETE",
      }),
    pin: (id: string) =>
      apiFetch<Lead>(`/api/v1/leads/${id}/pin`, {
        method: "PATCH",
      }),
    /** Toggles. When archiving or blocking, `reason` is the typed "Why" (optional). */
    archive: (id: string, reason?: string) =>
      apiFetch<Lead>(`/api/v1/leads/${id}/archive`, {
        method: "PATCH",
        ...(reason ? { body: JSON.stringify({ reason }) } : {}),
      }),
    block: (id: string, reason?: string) =>
      apiFetch<Lead>(`/api/v1/leads/${id}/block`, {
        method: "PATCH",
        ...(reason ? { body: JSON.stringify({ reason }) } : {}),
      }),
    release: (id: string) =>
      apiFetch<{ released: boolean }>(`/api/v1/leads/${id}/release`, {
        method: "PATCH",
      }),
    messages: async (id: string) => {
      const res = await apiFetch<Message[] | { data: Message[] }>(`/api/v1/leads/${id}/messages`);
      return Array.isArray(res) ? res : res.data || [];
    },
    callLogs: async (leadId: string) => {
      const res = await apiFetch<{ data: CallLog[] }>(`/api/v1/leads/${leadId}/call-logs`);
      return res.data || [];
    },
    preCallBrief: async (leadId: string, force = false) =>
      apiFetch<{ brief: string; opener: string }>(
        `/api/v1/leads/${leadId}/pre-call-brief${force ? "?force=true" : ""}`,
        { method: "POST" },
      ),
    exportUrl: (segment?: string) =>
      `${API_URL}/api/v1/leads/export${segment ? `?segment=${segment}` : ""}`,
    summary: (params: LeadFilters = {}) =>
      apiFetch<LeadsSummary>(`/api/v1/leads/summary?${leadFilterQuery(params)}`),
    exportLeads: async (params: LeadFilters = {}) => {
      const headers = await getAuthHeaders();
      const qs = leadFilterQuery(params);
      const res = await fetch(`${API_URL}/api/v1/leads/export?${qs}`, { headers });
      if (!res.ok) throw new Error(`Export failed: ${res.status} ${res.statusText}`);
      const blob = await res.blob();
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `leads_${{ A: "hot", B: "warm", C: "cold", D: "not_interested" }[params.segment ?? ""] ?? "all"}.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
    },
    exportAssigned: async () => {
      const headers = await getAuthHeaders();
      const res = await fetch(`${API_URL}/api/v1/leads/export-assigned`, { headers });
      if (!res.ok) throw new Error(`Export failed: ${res.status} ${res.statusText}`);
      const blob = await res.blob();
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `my_assigned_leads.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
    },
    assign: (leadId: string, callerId: string | null) =>
      apiFetch<Lead>(`/api/v1/leads/${leadId}/assign`, {
        method: "PATCH",
        body: JSON.stringify({ caller_id: callerId }),
      }),
    bulkAssign: (leadIds: string[], callerId: string | null) =>
      apiFetch<{ success: boolean; updated: number }>(`/api/v1/leads/bulk-assign`, {
        method: "POST",
        body: JSON.stringify({ lead_ids: leadIds, caller_id: callerId }),
      }),
    takeover: (leadId: string) =>
      apiFetch<{ success: boolean; assigned_to: string }>(`/api/v1/leads/${leadId}/takeover`, {
        method: "POST",
      }),
  },
  assignmentLog: {
    list: async (params?: { page?: number; limit?: number; caller_id?: string; segment?: string; from_date?: string; to_date?: string; by_hand?: boolean }) => {
      const qs = new URLSearchParams();
      if (params?.by_hand) qs.set("by_hand", "true");
      if (params?.page) qs.set("page", String(params.page));
      if (params?.limit) qs.set("limit", String(params.limit));
      if (params?.caller_id) qs.set("caller_id", params.caller_id);
      if (params?.segment) qs.set("segment", params.segment);
      if (params?.from_date) qs.set("from_date", params.from_date);
      if (params?.to_date) qs.set("to_date", params.to_date);
      return apiFetch<{ data: AssignmentLogEntry[]; meta: { total: number; page: number; limit: number } }>(`/api/v1/assignment-log?${qs.toString()}`);
    },
    summary: () =>
      apiFetch<AssignmentLogSummary>(`/api/v1/assignment-log/summary`),
    exportCsv: async (params?: { caller_id?: string; segment?: string; from_date?: string; to_date?: string; by_hand?: boolean }) => {
      const headers = await getAuthHeaders();
      const qs = new URLSearchParams({ format: "csv" });
      if (params?.by_hand) qs.set("by_hand", "true");
      if (params?.caller_id) qs.set("caller_id", params.caller_id);
      if (params?.segment) qs.set("segment", params.segment);
      if (params?.from_date) qs.set("from_date", params.from_date);
      if (params?.to_date) qs.set("to_date", params.to_date);
      const res = await fetch(`${API_URL}/api/v1/assignment-log?${qs.toString()}`, { headers });
      if (!res.ok) throw new Error(`Export failed: ${res.status} ${res.statusText}`);
      const blob = await res.blob();
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "assignment-log.csv";
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
    },
  },
  callers: {
    create: (name: string, phone: string) =>
      apiFetch<Caller>(`/api/v1/callers/`, {
        method: "POST",
        body: JSON.stringify({ name, phone }),
      }),
    update: (id: string, data: { name?: string; phone?: string; telecmi_agent_id?: string | null; telecmi_agent_password?: string | null; shift_start_hour?: number | null; shift_end_hour?: number | null }) =>
      apiFetch<Caller>(`/api/v1/callers/${id}`, {
        method: "PATCH",
        body: JSON.stringify(data),
      }),
    remove: (id: string) =>
      apiFetch<{ deleted: boolean }>(`/api/v1/callers/${id}`, { method: "DELETE" }),
    generateSyncToken: (id: string) =>
      apiFetch<{ sync_token: string }>(`/api/v1/callers/${id}/sync-token`, { method: "POST" }),
    getSyncToken: (id: string) =>
      apiFetch<{ sync_token: string }>(`/api/v1/callers/${id}/sync-token`, { method: "GET" }),
    list: async () => {
      const res = await apiFetch<{ data: Caller[]; admin_caller?: Caller | null }>(`/api/v1/callers/`);
      return { data: res.data || [], admin_caller: res.admin_caller ?? null };
    },
    logs: async (id: string) => {
      const res = await apiFetch<{ data: CallLog[] }>(`/api/v1/callers/${id}/logs`);
      return res.data || [];
    },
    myStatus: () =>
      apiFetch<{ status: string; caller_id: string | null }>(`/api/v1/callers/my-status`),
    setMyStatus: (status: "active" | "break" | "logged_out") =>
      apiFetch<{ status: string; changed_at: string }>(`/api/v1/callers/my-status`, {
        method: "PATCH",
        body: JSON.stringify({ status }),
      }),
    myStats: () =>
      apiFetch<CallerStats>(`/api/v1/callers/my-stats`),
    statusSummary: (id: string) =>
      apiFetch<{
        active_minutes_today: number;
        break_minutes_today: number;
        idle_minutes_today: number;
        current_status: string;
        since: string;
        first_login_at: string | null;
        last_logout_at: string | null;
        breaks: { started_at: string; ended_at: string | null; duration_minutes: number }[];
        scheduled_count: number;
      }>(`/api/v1/callers/${id}/status-summary`),
    getTimeline: (id: string, date?: string) => {
      const q = date ? `?date=${encodeURIComponent(date)}` : "";
      return apiFetch<{ data: TimelineEvent[] }>(`/api/v1/callers/${id}/timeline${q}`);
    },
    winners: () =>
      apiFetch<{ daily: Winner | null; monthly: Winner | null }>(`/api/v1/callers/winners`),
    myCallsToday: () =>
      apiFetch<{ data: CallLog[] }>(`/api/v1/callers/my-calls-today`).then(res => res.data || []),
    myPerformance: () =>
      apiFetch<{ target: number; achieved: number }>(`/api/v1/callers/my-performance`),
    updateTarget: (callerId: string, target: number) =>
      apiFetch<Caller>(`/api/v1/callers/${callerId}/target`, {
        method: "PATCH",
        body: JSON.stringify({ target }),
      }),
  },
  calls: {
    initiate: (target: { leadId?: string; phone?: string; callbackJobId?: string }, callerId?: string) =>
      apiFetch<{ call_log_id: string; call_sid: string; status: string; provider: "telecmi" | "sim_basic"; lead_id: string | null; lead_name: string | null; phone?: string | null }>(
        `/api/v1/calls/initiate`,
        { method: "POST", keepalive: true, body: JSON.stringify({ lead_id: target.leadId, phone: target.phone, caller_id: callerId, callback_job_id: target.callbackJobId }) }
      ),
    recent: async (limit = 20, callerId?: string, opts?: { today?: boolean }) => {
      const qs = new URLSearchParams({ limit: String(limit) });
      if (callerId) qs.set("caller_id", callerId);
      if (opts?.today) qs.set("today", "true");
      const res = await apiFetch<{ data: CallLog[] }>(`/api/v1/calls/recent?${qs.toString()}`);
      return res.data || [];
    },
    dialCheck: (phone: string, callerId?: string) => {
      const qs = new URLSearchParams({ phone });
      if (callerId) qs.set("caller_id", callerId);
      return apiFetch<DialCheck>(`/api/v1/calls/dial-check?${qs.toString()}`);
    },
    saveWrapup: (callLogId: string, payload: WrapupPayload) =>
      apiFetch<WrapupSaved>(`/api/v1/calls/${callLogId}/outcome`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      }),
    wrapupContext: (target: { leadId?: string; callLogId?: string }) => {
      const q = new URLSearchParams();
      if (target.leadId) q.set("lead_id", target.leadId);
      if (target.callLogId) q.set("call_log_id", target.callLogId);
      return apiFetch<WrapupContext>(`/api/v1/calls/wrapup-context?${q.toString()}`);
    },
    wrapupBooking: () => apiFetch<WrapupBookingOptions>(`/api/v1/calls/wrapup-booking`),
    wrapupBookingDays: (serviceId: string) =>
      apiFetch<{ dates: string[] }>(`/api/v1/calls/wrapup-booking/days?service_id=${encodeURIComponent(serviceId)}`),
    wrapupBookingTimes: (serviceId: string, date: string) =>
      apiFetch<{ times: WrapupBookingTime[] }>(
        `/api/v1/calls/wrapup-booking/times?service_id=${encodeURIComponent(serviceId)}&date=${encodeURIComponent(date)}`,
      ),
    statsToday: () =>
      apiFetch<{ calls_today: number; conversions_today: number }>(`/api/v1/calls/stats-today`),
    recentByLeads: (leadIds: string[]) =>
      apiFetch<Record<string, string>>(
        `/api/v1/calls/recent-by-leads?lead_ids=${leadIds.slice(0, 50).join(",")}`,
      ),
    deleteLog: (callLogId: string) =>
      apiFetch<{ deleted: boolean }>(`/api/v1/calls/${callLogId}`, { method: "DELETE" }),
    getLog: (callLogId: string) =>
      apiFetch<CallLog>(`/api/v1/calls/${callLogId}`),
    retryAi: (callLogId: string) =>
      apiFetch<{ ok: boolean }>(`/api/v1/calls/${callLogId}/retry-ai`, { method: "POST" }),
    /** English version of the transcript (first and last line only, same as the original). Made once, then kept. */
    translateTranscript: (callLogId: string) =>
      apiFetch<{ transcript_en: string; transcript_preview_en: TranscriptPreview | null; cached: boolean; already_english: boolean }>(
        `/api/v1/call-translate/${callLogId}`, { method: "POST" }, 130_000,
      ),
    alerts: (params: { type?: CallAlertType; caller_id?: string; seen?: boolean; page?: number; limit?: number } = {}) => {
      const q = new URLSearchParams();
      if (params.type) q.set("type", params.type);
      if (params.caller_id) q.set("caller_id", params.caller_id);
      q.set("seen", String(params.seen ?? false));
      q.set("page", String(params.page ?? 1));
      q.set("limit", String(params.limit ?? 20));
      return apiFetch<{ data: CallAlert[]; total: number; page: number; limit: number }>(`/api/v1/calls/alerts?${q}`);
    },
    alertCount: () => apiFetch<{ count: number }>("/api/v1/calls/alerts/count"),
    markAlertSeen: (alertId: string) =>
      apiFetch<CallAlert>(`/api/v1/calls/alerts/${alertId}/seen`, { method: "POST" }),
    getPendingWrapups: () =>
      apiFetch<CallLog[]>(`/api/v1/calls/pending-wrapups`),
    pendingWrapupsSummary: () =>
      apiFetch<PendingWrapupSummary[]>(`/api/v1/calls/pending-wrapups/summary`),
    dismissFeedback: (callLogId: string, reason: string) =>
      apiFetch<{ dismissed: boolean }>(`/api/v1/calls/${callLogId}/dismiss-feedback`, {
        method: "POST",
        body: JSON.stringify({ reason }),
      }),
    nextLead: (callerId?: string) =>
      apiFetch<Lead>(`/api/v1/calls/next-lead${callerId ? `?caller_id=${callerId}` : ""}`),
    assignmentMode: () =>
      apiFetch<{ mode: "push" | "pull"; enabled: boolean; calling_provider: "telecmi" | "sim_basic" }>(`/api/v1/calls/assignment-mode`),
    sendToMobile: (leadId: string, callerId?: string | null) =>
      apiFetch<{
        sent: boolean;
        lead_id: string;
        caller_id: string | null;
        push_url: string;
        push_configured: boolean;
        subscription_count: number;
      }>(`/api/v1/calls/send-to-mobile`, {
        method: "POST",
        body: JSON.stringify({ lead_id: leadId, caller_id: callerId || undefined }),
      }),
  },
  notes: {
    leadsWithActivity: () =>
      apiFetch<{ data: { id: string; name: string | null; phone: string; score: number; segment: string; assigned_to: string | null }[] }>(
        `/api/v1/lead-notes/leads-with-activity`
      ),
    all: () =>
      apiFetch<{ data: NoteWithLead[] }>(`/api/v1/lead-notes/all`),
    update: (noteId: string, data: { content?: string; is_pinned?: boolean; tags?: string[] }) =>
      apiFetch<{ id: string; content: string; is_pinned: boolean; tags: string[] }>(
        `/api/v1/lead-notes/note/${noteId}`,
        { method: "PATCH", body: JSON.stringify(data) }
      ),
    delete: (noteId: string) =>
      apiFetch<{ deleted: boolean }>(`/api/v1/lead-notes/note/${noteId}`, { method: "DELETE" }),
  },
  callReview: {
    leads: (range: ReviewRange) =>
      apiFetch<{ data: ReviewLead[]; truncated: boolean }>(`/api/v1/call-review/leads?${reviewQuery(range)}`),
    leadCalls: async (leadId: string, range: ReviewRange) => {
      const res = await apiFetch<{ data: CallLog[] }>(`/api/v1/call-review/leads/${leadId}/calls?${reviewQuery(range)}`);
      return res.data || [];
    },
    /** Sends the call's coach tip to that telecaller's bell, once per call. */
    shareTip: (callLogId: string) =>
      apiFetch<{ shared: boolean; already: boolean; to: string }>(
        `/api/v1/call-review/calls/${encodeURIComponent(callLogId)}/share-tip`,
        { method: "POST" },
      ),
  },
  segments: {
    templates: async () => {
      const res = await apiFetch<{ data: SegmentTemplate[] }>(`/api/v1/segments/templates`);
      return res.data || [];
    },
    saveTemplate: (segment: string, message: string, enabled = true) =>
      apiFetch<SegmentTemplate>(`/api/v1/segments/templates/${segment}`, {
        method: "PUT",
        body: JSON.stringify({ message, enabled }),
      }),
  },
  broadcasts: {
    history: async () => {
      const res = await apiFetch<{ data: BroadcastHistoryItem[] }>("/api/v1/upload/history");
      return res.data || [];
    },
  },
  reengagement: {
    listSteps: async (params?: { type?: string; broadcast_id?: string }) => {
      const qs = new URLSearchParams();
      if (params?.type) qs.set("type", params.type);
      if (params?.broadcast_id) qs.set("broadcast_id", params.broadcast_id);
      const res = await apiFetch<{ data: ReengagementStep[] }>(`/api/v1/reengagement/steps?${qs}`);
      return res.data || [];
    },
    createStep: (data: {
      type: "campaign_reply";
      broadcast_id?: string | null;
      delay_hours: number;
      target_segments: string[];
      target_sources?: string[] | null;
      message_type: "freeform" | "template";
      message_content?: string | null;
      template_name?: string | null;
      template_variables?: string[] | null;
      fallback_template_name?: string | null;
      fallback_template_variables?: string[] | null;
    }) =>
      apiFetch<ReengagementStep>(`/api/v1/reengagement/steps`, {
        method: "POST",
        body: JSON.stringify(data),
      }),
    updateStep: (
      stepId: string,
      data: {
        delay_hours: number;
        target_segments: string[];
        target_sources?: string[] | null;
        message_type: "freeform" | "template";
        message_content?: string | null;
        template_name?: string | null;
        template_variables?: string[] | null;
        fallback_template_name?: string | null;
        fallback_template_variables?: string[] | null;
      }
    ) =>
      apiFetch<ReengagementStep>(`/api/v1/reengagement/steps/${stepId}`, {
        method: "PATCH",
        body: JSON.stringify(data),
      }),
    deleteStep: (stepId: string) =>
      apiFetch<{ success: boolean }>(`/api/v1/reengagement/steps/${stepId}`, {
        method: "DELETE",
      }),
    getLogs: async (stepId?: string) => {
      const qs = stepId ? `?step_id=${stepId}` : "";
      const res = await apiFetch<{ data: ReengagementLog[] }>(`/api/v1/reengagement/logs${qs}`);
      return res.data || [];
    },
  },
  leadReplyFollowUps: {
    list: () => apiFetch<{ data: LeadReplyFollowUp[]; settings: LeadReplySettings }>("/api/v1/lead-reply-followups"),
    create: (body: LeadReplyFollowUpBody) =>
      apiFetch<LeadReplyFollowUp>("/api/v1/lead-reply-followups", { method: "POST", body: JSON.stringify(body) }),
    update: (id: string, body: LeadReplyFollowUpBody) =>
      apiFetch<LeadReplyFollowUp>(`/api/v1/lead-reply-followups/${id}`, { method: "PUT", body: JSON.stringify(body) }),
    remove: (id: string) =>
      apiFetch<{ deleted: boolean }>(`/api/v1/lead-reply-followups/${id}`, { method: "DELETE" }),
    forms: () => apiFetch<{ data: { form_id: string; name: string; status: string | null }[] }>("/api/v1/lead-reply-followups/forms"),
    history: (id: string, page: number) =>
      apiFetch<LeadReplyHistoryPage>(`/api/v1/lead-reply-followups/${id}/history?page=${page}`),
    saveSettings: (body: LeadReplySettings) =>
      apiFetch<LeadReplySettings>("/api/v1/lead-reply-followups/settings", { method: "PUT", body: JSON.stringify(body) }),
  },
  campaignFollowUps: {
    list: () => apiFetch<{ data: CampaignFollowUp[]; settings: LeadReplySettings }>("/api/v1/campaign-followups"),
    broadcasts: () => apiFetch<{ data: CampaignBroadcastOption[] }>("/api/v1/campaign-followups/broadcasts"),
    create: (body: CampaignFollowUpBody) =>
      apiFetch<CampaignFollowUp>("/api/v1/campaign-followups", { method: "POST", body: JSON.stringify(body) }),
    update: (id: string, body: CampaignFollowUpBody) =>
      apiFetch<CampaignFollowUp>(`/api/v1/campaign-followups/${id}`, { method: "PUT", body: JSON.stringify(body) }),
    remove: (id: string) =>
      apiFetch<{ deleted: boolean }>(`/api/v1/campaign-followups/${id}`, { method: "DELETE" }),
    history: (id: string, page: number) =>
      apiFetch<CampaignHistoryPage>(`/api/v1/campaign-followups/${id}/history?page=${page}`),
  },
  knowledge: {
    listDocuments: async () => {
      const res = await apiFetch<{ data: Array<{
        id: string;
        name: string;
        size_bytes: number;
        file_type: string;
        status: string;
        created_at: string;
        chunk_count?: number;
        error_message?: string | null;
        campaign_tag_id?: string | null;
        /** Businesses on one number: null / missing = Shared. Absent until migration 369 is live. */
        business_line_id?: string | null;
        /** False when Aira can't run a vector search over this file. */
        searchable?: boolean;
        search_issue?: null | "no_jina_key" | "not_indexed";
        /** The file reads like rules (checked after upload, no AI). null until the check has run. */
        looks_like_instructions?: boolean | null;
        instruction_lines?: number | null;
        /** True when only the first 50,000 characters were read. */
        text_truncated?: boolean | null;
        /** A plain-words note about this file, e.g. "Upload this file again to use it." */
        notice?: string | null;
      }> }>(`/api/v1/knowledge/documents`);
      return res.data || [];
    },
    uploadDocument: async (
      file: File,
      campaignTagId?: string | null,
      replacesDocumentId?: string | null,
      businessLineId?: string | null,
    ) => {
      const authHeaders = await getAuthHeaders();
      const fd = new FormData();
      fd.append("file", file);
      if (campaignTagId) fd.append("campaign_tag_id", campaignTagId);
      if (replacesDocumentId) fd.append("replaces_document_id", replacesDocumentId);
      if (businessLineId) fd.append("business_line_id", businessLineId);
      const res = await fetch(`${API_URL}/api/v1/knowledge/upload-document`, {
        method: "POST",
        body: fd,
        headers: { ...authHeaders },
      });
      if (!res.ok) {
        const err = await res.json().catch(() => null);
        throw new Error(typeof err?.detail === "string" ? err.detail : "Upload failed");
      }
      return res.json();
    },
    /** Moves a file (and its searchable chunks) to one business, or back to Shared (null). */
    setDocumentBusinessLine: (docId: string, businessLineId: string | null) =>
      apiFetch<{ id: string; business_line_id: string | null }>(`/api/v1/knowledge/documents/${docId}/business-line`, {
        method: "PATCH",
        body: JSON.stringify({ business_line_id: businessLineId }),
      }),
    deleteDocument: (id: string) =>
      apiFetch<{ success: boolean }>(`/api/v1/knowledge/documents/${id}`, { method: "DELETE" }),
    /** Which of the 8 Business Kit headings Aira already has (no AI call). */
    readiness: () =>
      apiFetch<{ data: KnowledgeReadinessItem[] }>(`/api/v1/knowledge/readiness`),
    updateFacts: (id: string, text: string) =>
      apiFetch<{ success: boolean; full_text: string }>(`/api/v1/knowledge/documents/${id}/facts`, {
        method: "PUT",
        body: JSON.stringify({ text }),
      }),
    listVersions: async (kind: "description" | "facts", documentId?: string) => {
      const qs = new URLSearchParams({ kind });
      if (documentId) qs.set("document_id", documentId);
      const res = await apiFetch<{ data: KnowledgeVersion[] }>(`/api/v1/knowledge/versions?${qs.toString()}`);
      return res.data || [];
    },
    restoreVersion: (versionId: string) =>
      apiFetch<{ success: boolean; kind: "description" | "facts" }>(
        `/api/v1/knowledge/versions/${versionId}/restore`,
        { method: "POST" },
      ),
    documentContent: (id: string) =>
      apiFetch<KnowledgeDocContent>(`/api/v1/knowledge/documents/${id}/content`),
    documentDownloadUrl: (id: string) =>
      apiFetch<{ url: string; name: string }>(`/api/v1/knowledge/documents/${id}/download`),
    listCampaignTags: async () => {
      const res = await apiFetch<{ data: Array<{ id: string; name: string; color?: string }> }>(`/api/v1/broadcast-tags/`);
      return res.data || [];
    },
  },
  catalog: {
    item: (itemId: string) => apiFetch<CatalogItemDetail>(`/api/v1/catalog/items/${encodeURIComponent(itemId)}`),
    correctStock: (itemId: string, body: { variant_id?: string | null; to: number; why: StockWhy; photo_path?: string }) =>
      apiFetch<CatalogItemDetail>(`/api/v1/catalog/items/${encodeURIComponent(itemId)}/correct-stock`, { method: "POST", body: JSON.stringify(body) }),
    /** A photo of damaged pieces (JPG, PNG or WebP, up to 5 MB). Pass the returned path to correctStock. */
    uploadStockPhoto: async (itemId: string, file: File): Promise<{ path: string; url: string }> => {
      const authHeaders = await getAuthHeaders();
      const fd = new FormData();
      fd.append("file", file);
      const res = await fetch(`${API_URL}/api/v1/catalog/items/${encodeURIComponent(itemId)}/stock-photo`, {
        method: "POST",
        body: fd,
        headers: { ...authHeaders },
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: "Couldn't upload the photo" }));
        throw new Error(err.detail || "Couldn't upload the photo");
      }
      return res.json();
    },
    /** Upload price list (backend services/price_list.py): read -> preview -> check -> apply. */
    priceListRead: (file: File) => {
      const fd = new FormData();
      fd.append("file", file);
      return smsMultipart<PriceListPreview>("/api/v1/catalog/price-list/read", fd);
    },
    priceListCheck: (rows: PriceListRowInput[]) =>
      apiFetch<PriceListPreview>("/api/v1/catalog/price-list/check", { method: "POST", body: JSON.stringify({ rows }) }, 60_000),
    priceListApply: (rows: PriceListRowInput[]) =>
      apiFetch<PriceListResult>("/api/v1/catalog/price-list/apply", { method: "POST", body: JSON.stringify({ rows }) }, 120_000),
    priceListSamplePath: "/api/v1/catalog/price-list/sample.csv",
    /** Shop files the AI sends: price lists, size charts, videos (backend services/catalog_files.py). */
    files: () => apiFetch<ShopFilesView>(`/api/v1/catalog/files`),
    uploadFile: (file: File, fields: { title?: string; send_when?: string; catalog_item_id?: string | null }) => {
      const fd = new FormData();
      fd.append("file", file);
      if (fields.title) fd.append("title", fields.title);
      if (fields.send_when) fd.append("send_when", fields.send_when);
      if (fields.catalog_item_id) fd.append("catalog_item_id", fields.catalog_item_id);
      return smsMultipart<ShopFile>(`/api/v1/catalog/files`, fd);
    },
    updateFile: (id: string, body: Partial<Pick<ShopFile, "title" | "send_when" | "ai_enabled" | "catalog_item_id">>) =>
      apiFetch<ShopFile>(`/api/v1/catalog/files/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(body) }),
    deleteFile: (id: string) =>
      apiFetch<{ deleted: boolean }>(`/api/v1/catalog/files/${encodeURIComponent(id)}`, { method: "DELETE" }),
    /** Asked but out of stock (backend services/stock_asks.py). */
    stockAsks: (days = 30) => apiFetch<StockAsks>(`/api/v1/catalog/stock-asks?days=${days}`),
    stockAsksCsvPath: (days = 30) => `/api/v1/catalog/stock-asks.csv?days=${days}`,
    stockOverview: () => apiFetch<StockOverview>(`/api/v1/stock/overview`),
    batches: () => apiFetch<BatchesOverview>(`/api/v1/stock/batches`),
    stockCounts: () => apiFetch<StockCountsView>(`/api/v1/stock/counts`),
    startCount: (placeId: string, sections: string[]) =>
      apiFetch<StockCountRow>(`/api/v1/stock/counts`, { method: "POST", body: JSON.stringify({ place_id: placeId, sections }) }),
    countLine: (countId: string, body: { item_id: string; variant_id: string | null; section?: string; qty?: number; add?: number }) =>
      apiFetch<CountLine>(`/api/v1/stock/counts/${encodeURIComponent(countId)}/lines`, { method: "POST", body: JSON.stringify(body) }),
    countReason: (lineId: string, reason: CountReason | null) =>
      apiFetch<{ ok: boolean }>(`/api/v1/stock/counts/lines/${encodeURIComponent(lineId)}`, { method: "PATCH", body: JSON.stringify({ reason }) }),
    countAction: (countId: string, action: "pause" | "resume" | "cancel" | "finish") =>
      apiFetch<{ ok?: boolean; changed?: number; loss_paise?: number; gain_paise?: number; not_applied?: number }>(`/api/v1/stock/counts/${encodeURIComponent(countId)}/${action}`, { method: "POST" }),
    stockCorrections: () => apiFetch<{ data: StockCorrection[] }>(`/api/v1/stock/corrections`),
    labelOptions: () => apiFetch<LabelOptions>(`/api/v1/stock/labels/options`),
    labels: (body: { source: "stock_in" | "pick" | "no_code"; stock_in_id?: string; lines?: { item_id: string; variant_id: string | null; qty: number }[]; save?: boolean }) =>
      apiFetch<{ labels: PrintLabel[]; kept_company: number; shop_name: string }>(`/api/v1/stock/labels`, { method: "POST", body: JSON.stringify(body) }),
    scan: (code: string) => apiFetch<ScanResult>(`/api/v1/stock/scan?code=${encodeURIComponent(code)}`),
    itemCodes: (itemId: string) =>
      apiFetch<{ data: { variant_id: string | null; code: string; company: boolean }[] }>(`/api/v1/stock/items/${encodeURIComponent(itemId)}/codes`),
    setCompanyCode: (itemId: string, variantId: string | null, code: string) =>
      apiFetch<{ ok: boolean }>(`/api/v1/stock/items/${encodeURIComponent(itemId)}/company-code`, { method: "PUT", body: JSON.stringify({ variant_id: variantId, code }) }),
    itemBatches: (itemId: string, variantId?: string | null) =>
      apiFetch<{ data: SellableBatch[] }>(`/api/v1/stock/items/${encodeURIComponent(itemId)}/batches${variantId ? `?variant_id=${encodeURIComponent(variantId)}` : ""}`),
    setBatchTracking: (itemId: string, on: boolean) =>
      apiFetch<{ ok: boolean }>(`/api/v1/stock/items/${encodeURIComponent(itemId)}/batch-tracking`, { method: "PUT", body: JSON.stringify({ on }) }),
    updateBatch: (id: string, body: { discount_pct?: number; sell_first?: boolean }) =>
      apiFetch<{ ok: boolean }>(`/api/v1/stock/batches/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(body) }),
    writeOffBatch: (id: string, quantity?: number) =>
      apiFetch<{ ok: boolean; quantity: number }>(`/api/v1/stock/batches/${encodeURIComponent(id)}/write-off`, { method: "POST", body: JSON.stringify({ quantity }) }),
    returnBatch: (id: string, quantity?: number) =>
      apiFetch<{ ok: boolean; quantity: number; credit_paise: number }>(`/api/v1/stock/batches/${encodeURIComponent(id)}/return`, { method: "POST", body: JSON.stringify({ quantity }) }),
    placeStaff: () => apiFetch<{ data: { user_id: string; name: string; owner: boolean; place_id: string | null }[] }>(`/api/v1/stock/places/staff`),
    setPlaceStaff: (userId: string, placeId: string | null) =>
      apiFetch<{ ok: boolean }>(`/api/v1/stock/places/staff`, { method: "PUT", body: JSON.stringify({ user_id: userId, place_id: placeId }) }),
    saveStockPlaces: (places: StockPlace[]) =>
      apiFetch<{ data: StockPlace[] }>(`/api/v1/stock/places`, { method: "PUT", body: JSON.stringify({ places }) }),
    sendStockMove: (body: { from_place_id: string; to_place_id: string; note?: string; lines: StockMoveLineInput[] }) =>
      apiFetch<{ id: string }>(`/api/v1/stock/moves`, { method: "POST", body: JSON.stringify(body) }),
    finishStockMove: (id: string, received: boolean) =>
      apiFetch<{ ok: boolean }>(`/api/v1/stock/moves/${encodeURIComponent(id)}/${received ? "received" : "cancel"}`, { method: "POST" }),
    backInStock: (body: { catalog_item_id: string; variant_id: string | null }) =>
      apiFetch<BackInStockResult>(`/api/v1/catalog/stock-asks/back-in-stock`, { method: "POST", body: JSON.stringify(body) }, 90_000),
    saveBackInStockMessage: (body: { language: BackInStockLanguage; body: string | null }) =>
      apiFetch<BackInStockMessage>(`/api/v1/catalog/stock-asks/message`, { method: "PUT", body: JSON.stringify(body) }),
    submitBackInStockTemplate: () =>
      apiFetch<{ template_status: BackInStockTemplateStatus }>(`/api/v1/catalog/stock-asks/message/submit`, { method: "POST" }, 60_000),
    metaStatus: () => apiFetch<MetaCatalogueStatus>(`/api/v1/catalog/meta`),
    metaAction: (action: "on" | "off" | "again") =>
      apiFetch<MetaCatalogueStatus>(`/api/v1/catalog/meta`, { method: "POST", body: JSON.stringify({ action }) }),
    variants: (itemId: string) =>
      apiFetch<CatalogVariantsGrid>(`/api/v1/catalog/items/${encodeURIComponent(itemId)}/variants`),
    saveVariants: (itemId: string, body: { sizes: string[]; colours: string[]; cells: { size: string | null; colour: string | null; stock: number; price_paise?: number | null }[] }) =>
      apiFetch<CatalogVariantsGrid>(`/api/v1/catalog/items/${encodeURIComponent(itemId)}/variants`, { method: "PUT", body: JSON.stringify(body) }),
    adjustStock: (
      itemId: string,
      data: { delta: number; reason: "restock" | "adjustment" | "return"; note?: string }
    ) =>
      apiFetch<{ ok: boolean; tracked: boolean; quantity_after: number | null }>(
        `/api/v1/catalog/items/${itemId}/stock`,
        { method: "POST", body: JSON.stringify(data) }
      ),
    stockMovements: async (itemId: string) => {
      const res = await apiFetch<{ data: StockMovement[] }>(`/api/v1/catalog/items/${itemId}/stock-movements`);
      return res.data || [];
    },
    listItems: async (q?: string) => {
      const qs = q ? `?q=${encodeURIComponent(q)}` : "";
      const res = await apiFetch<{ data: CatalogItem[] }>(`/api/v1/catalog/items${qs}`);
      return res.data || [];
    },
    createItem: (data: {
      name: string;
      item_type: string;
      description?: string | null;
      attributes?: Record<string, string>;
      variant_group_id?: string | null;
      price_paise?: number | null;
      price_note?: string | null;
      stock_quantity?: number | null;
      gst_rate?: number | null;
      cost_price_paise?: number | null;
      hsn_code?: string | null;
      low_stock_at?: number | null;
      business_line_id?: string | null;
    }) =>
      apiFetch<CatalogItem>(`/api/v1/catalog/items`, {
        method: "POST",
        body: JSON.stringify(data),
      }),
    updateItem: (
      id: string,
      data: Partial<
        Pick<
          CatalogItem,
          | "name"
          | "item_type"
          | "description"
          | "status"
          | "attributes"
          | "variant_group_id"
          | "price_paise"
          | "price_note"
          | "stock_quantity"
          | "gst_rate"
          | "cost_price_paise"
          | "hsn_code"
          | "low_stock_at"
          | "business_line_id"
        >
      >
    ) =>
      apiFetch<CatalogItem>(`/api/v1/catalog/items/${id}`, {
        method: "PATCH",
        body: JSON.stringify(data),
      }),
    deleteItem: (id: string) =>
      apiFetch<{ success: boolean }>(`/api/v1/catalog/items/${id}`, {
        method: "DELETE",
      }),
    uploadMedia: async (itemId: string, file: File, label?: string): Promise<CatalogMedia> => {
      const authHeaders = await getAuthHeaders();
      const fd = new FormData();
      fd.append("file", file);
      if (label) fd.append("label", label);
      const res = await fetch(`${API_URL}/api/v1/catalog/items/${itemId}/media`, {
        method: "POST",
        body: fd,
        headers: { ...authHeaders },
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: "Media upload failed" }));
        throw new Error(err.detail || "Media upload failed");
      }
      return res.json();
    },
    listMedia: async () => {
      const res = await apiFetch<{ data: CatalogMedia[] }>(`/api/v1/catalog/media`);
      return res.data || [];
    },
    updateMedia: (id: string, data: { label?: string; colour?: string | null }) =>
      apiFetch<CatalogMedia>(`/api/v1/catalog/media/${id}`, {
        method: "PATCH",
        body: JSON.stringify(data),
      }),
    reorderMedia: (itemId: string, mediaIds: string[]) =>
      apiFetch<{ success: boolean }>(`/api/v1/catalog/items/${itemId}/media/reorder`, {
        method: "PATCH",
        body: JSON.stringify({ media_ids: mediaIds }),
      }),
    deleteMedia: (id: string) =>
      apiFetch<{ success: boolean }>(`/api/v1/catalog/media/${id}`, {
        method: "DELETE",
      }),
    getAiRules: () => apiFetch<CatalogAiRules>(`/api/v1/catalog/ai-rules`),
    updateAiRules: (data: Partial<Pick<CatalogAiRules, "can_recommend" | "can_send_images" | "max_images_per_reply">>) =>
      apiFetch<CatalogAiRules>(`/api/v1/catalog/ai-rules`, {
        method: "PATCH",
        body: JSON.stringify(data),
      }),
    listVariantGroups: async () => {
      const res = await apiFetch<{ data: CatalogVariantGroup[] }>(`/api/v1/catalog/variant-groups`);
      return res.data || [];
    },
    createVariantGroup: (data: { name: string; item_type?: string }) =>
      apiFetch<CatalogVariantGroup>(`/api/v1/catalog/variant-groups`, {
        method: "POST",
        body: JSON.stringify(data),
      }),
    reindex: () =>
      apiFetch<{ success: boolean; items_embedded: number; items_total: number }>(`/api/v1/catalog/reindex`, {
        method: "POST",
      }),
  },
  aiTune: {
    description: async () => {
      const res = await apiFetch<{ description: string }>(`/api/v1/ai-tune/description`);
      return res.description || "";
    },
    // Headings, section targets, missing-heading labels and the blank starter text.
    profile: () => apiFetch<ProfileResponse>(`/api/v1/ai-tune/profile`),
    updateDescription: (description: string) =>
      apiFetch<{ description: string }>(`/api/v1/ai-tune/description`, {
        method: "PUT",
        body: JSON.stringify({ description }),
      }),
  },
  system: {
    status: () => apiFetch<SystemStatus>(`/api/v1/system/status`),
  },
  analytics: {
    overview: () => apiFetch<AnalyticsOverview>(`/api/v1/analytics/overview`),
    adPerformance: () => apiFetch<AdPerformanceSummary>(`/api/v1/analytics/ad-performance`),
    telecalling: () => apiFetch<TelecallingAnalytics>(`/api/v1/analytics/telecalling`),
    funnel: () => apiFetch<FunnelAnalytics>(`/api/v1/analytics/funnel`),
    overviewExtended: (range: "today" | "7d" | "30d" = "7d") =>
      apiFetch<AnalyticsOverviewExtended>(`/api/v1/analytics/overview?range=${range}`),
    messaging: (channel: string = "all", range: "today" | "7d" | "30d" = "7d") =>
      apiFetch<MessagingAnalytics>(`/api/v1/analytics/messaging?channel=${channel}&range=${range}`),
    telecallingExtended: (params?: { from?: string; to?: string }) => {
      const qs = new URLSearchParams();
      if (params?.from) qs.set("from", params.from);
      if (params?.to) qs.set("to", params.to);
      const s = qs.toString();
      return apiFetch<TelecallingAnalyticsExtended>(`/api/v1/analytics/telecalling${s ? `?${s}` : ""}`);
    },
    funnelExtended: () =>
      apiFetch<FunnelAnalyticsExtended>(`/api/v1/analytics/funnel`),
    templatePerformance: async (range: string) => {
      const res = await apiFetch<{ data: TemplatePerformanceRow[] }>(`/api/v1/analytics/template-performance?${range}`);
      return res.data || [];
    },
    inbound: (range: string) =>
      apiFetch<{
        kpis: {
          today: { total: number; organic: number; ad: number };
          range: { total: number; organic: number; ad: number };
        };
        daily: { day: string; organic: number; ad: number }[];
        by_segment: { A: number; B: number; C: number; D: number };
        by_channel: { whatsapp: number; instagram: number; facebook: number; telegram: number };
      }>(`/api/v1/analytics/inbound?range=${range}`),
    callerTimeline: (callerId: string, date: string) =>
      apiFetch<{ data: TimelineEvent[] }>(`/api/v1/analytics/caller-timeline?caller_id=${encodeURIComponent(callerId)}&date=${encodeURIComponent(date)}`),
    /** Scored calls in the window, lowest score first. */
    qaQueue: (params: { from: string; to: string; callerId?: string | null; page?: number; limit?: number }) => {
      const qs = new URLSearchParams({ from: params.from, to: params.to, page: String(params.page ?? 1), limit: String(params.limit ?? 10) });
      if (params.callerId) qs.set("caller_id", params.callerId);
      return apiFetch<{ data: CallLog[]; total: number; page: number; limit: number }>(`/api/v1/analytics/qa-queue?${qs.toString()}`);
    },
    compare: (params: CompareParams) => {
      const qs = new URLSearchParams({ preset: params.preset });
      if (params.start) qs.set("start", params.start);
      if (params.end) qs.set("end", params.end);
      qs.set("comparison", params.comparison);
      if (params.comparison === "custom") {
        qs.set("comparison_start", params.comparison_start);
        qs.set("comparison_end", params.comparison_end);
      }
      return apiFetch<ComparePayload>(`/api/v1/analytics/compare?${qs.toString()}`);
    },
    exportCompareCsv: async (params: CompareParams) => {
      const headers = await getAuthHeaders();
      const qs = new URLSearchParams({ preset: params.preset });
      if (params.start) qs.set("start", params.start);
      if (params.end) qs.set("end", params.end);
      qs.set("comparison", params.comparison);
      if (params.comparison === "custom") {
        qs.set("comparison_start", params.comparison_start);
        qs.set("comparison_end", params.comparison_end);
      }
      const res = await fetch(`${API_URL}/api/v1/analytics/compare/export?${qs.toString()}`, { headers });
      if (!res.ok) throw new Error(`Export failed: ${res.status} ${res.statusText}`);
      const blob = await res.blob();
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "period_comparison.csv";
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
    },
    exportTelecallingCsv: async (since?: string, until?: string) => {
      const headers = await getAuthHeaders();
      const qs = new URLSearchParams({ format: "csv" });
      if (since) qs.set("since", since);
      if (until) qs.set("until", until);
      const res = await fetch(`${API_URL}/api/v1/analytics/telecalling/export?${qs.toString()}`, { headers });
      if (!res.ok) throw new Error(`Export failed: ${res.status} ${res.statusText}`);
      const blob = await res.blob();
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "telecalling_performance.csv";
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
    },
  },
  insights: {
    whatsapp: (params?: { range?: string; since?: string; until?: string; source?: string }) => {
      const qs = new URLSearchParams();
      if (params?.range) qs.set("range", params.range);
      if (params?.since) qs.set("since", params.since);
      if (params?.until) qs.set("until", params.until);
      if (params?.source) qs.set("source", params.source);
      const q = qs.toString();
      return apiFetch(`/api/v1/insights/whatsapp${q ? `?${q}` : ""}`);
    },
    sync: () => apiFetch(`/api/v1/insights/sync`, { method: "POST" }),
    trends: (range = "30d") => apiFetch(`/api/v1/insights/trends?range=${range}`),
  },
  home: {
    today: () => apiFetch<HomeToday>(`/api/v1/home/today`),
    layout: () => apiFetch<HomeLayout>(`/api/v1/home/layout`),
    /** 503 = the layouts table is not ready yet; 422 = unknown key, duplicate or more than 12. */
    saveLayout: (body: HomeLayoutSave) =>
      apiFetch<HomeLayout>(`/api/v1/home/layout`, { method: "PUT", body: JSON.stringify(body) }),
    /** "Back to the suggested set". */
    resetLayout: () => apiFetch<HomeLayout>(`/api/v1/home/layout`, { method: "DELETE" }),
  },
  followUps: {
    summary: () => apiFetch<FollowUpSummary>(`/api/v1/follow-ups/summary`),
    run: (limit = 20) =>
      apiFetch<FollowUpRunResult>(`/api/v1/follow-ups/run?limit=${limit}`, {
        method: "POST",
      }),
    rescheduleCallback: (jobId: string, scheduledFor: string) =>
      apiFetch<{ success: boolean; data: unknown }>(`/api/v1/follow-ups/callback/${jobId}/reschedule`, {
        method: "PATCH",
        body: JSON.stringify({ scheduled_for: scheduledFor }),
      }),
    callbacksBoard: () =>
      apiFetch<{ data: CallbackBoardItem[] }>(`/api/v1/follow-ups/callbacks/board`),
    callbacksStats: () =>
      apiFetch<{ kept: number; due: number; percent: number | null; days: number }>(`/api/v1/follow-ups/callbacks/stats`),
    scheduleCallback: (leadId: string, scheduledFor: string, note?: string) =>
      apiFetch<unknown>(`/api/v1/follow-ups/callback`, {
        method: "POST",
        body: JSON.stringify({ lead_id: leadId, scheduled_for: scheduledFor, note: note || null }),
      }),
  },
  settings: {
    getAiAutoReply: () =>
      apiFetch<{ enabled: boolean }>(`/api/v1/settings/ai-auto-reply`),
    getAutoReplySources: () =>
      apiFetch<{ sources: AutoReplySource[] }>(`/api/v1/settings/auto-reply-sources`),
    getTelecallingConfig: () =>
      apiFetch<TelecallingConfig>(`/api/v1/settings/telecalling-config`),
  },
  upload: {
    leads: async (
      file: File,
      options?: {
        campaignMessage?: string;
        segmentOverride?: string;
        platform?: string;
        campaignName?: string;
        externalCampaignId?: string;
        adSetName?: string;
        externalAdSetId?: string;
        adName?: string;
        externalAdId?: string;
        utmSource?: string;
        utmCampaign?: string;
        utmContent?: string;
        spendInr?: string;
      },
    ) => {
      const fd = new FormData();
      fd.append("file", file);
      if (options?.campaignMessage) fd.append("campaign_message", options.campaignMessage);
      if (options?.segmentOverride) fd.append("segment_override", options.segmentOverride);
      if (options?.platform) fd.append("platform", options.platform);
      if (options?.campaignName) fd.append("campaign_name", options.campaignName);
      if (options?.externalCampaignId) fd.append("external_campaign_id", options.externalCampaignId);
      if (options?.adSetName) fd.append("ad_set_name", options.adSetName);
      if (options?.externalAdSetId) fd.append("external_ad_set_id", options.externalAdSetId);
      if (options?.adName) fd.append("ad_name", options.adName);
      if (options?.externalAdId) fd.append("external_ad_id", options.externalAdId);
      if (options?.utmSource) fd.append("utm_source", options.utmSource);
      if (options?.utmCampaign) fd.append("utm_campaign", options.utmCampaign);
      if (options?.utmContent) fd.append("utm_content", options.utmContent);
      if (options?.spendInr) fd.append("spend_inr", options.spendInr);
      const authHeaders = await getAuthHeaders();
      const res = await fetch(`${API_URL}/api/v1/upload/leads`, { method: "POST", body: fd, headers: { ...authHeaders } });
      if (!res.ok) throw new Error(`Upload failed ${res.status}: ${await res.text()}`);
      return res.json() as Promise<{
        total: number;
        inserted: number;
        skipped: number;
        attributed: number;
        campaign_sent: number;
        campaign_failed: number;
      }>;
    },
  },
  onboarding: {
    status: () =>
      apiFetch<{ has_tenant: boolean; tenant_id?: string; role?: string }>("/api/v1/onboarding/status"),
    create: (name: string) =>
      apiFetch<{ tenant_id: string; already_exists: boolean }>("/api/v1/onboarding/", {
        method: "POST",
        body: JSON.stringify({ name }),
      }),
    starters: () =>
      apiFetch<{ data: VerticalStarter[] }>("/api/v1/onboarding/starters"),
    applyStarter: (key: string, force = false) =>
      apiFetch<{ applied: string }>("/api/v1/onboarding/apply-starter", {
        method: "POST",
        body: JSON.stringify({ key, force }),
      }),
    interviewQuestions: () =>
      apiFetch<{ data: InterviewQuestion[] }>("/api/v1/onboarding/interview/questions"),
    interviewDraft: (answers: { question_id: string; answer: string }[]) =>
      apiFetch<InterviewDraft>("/api/v1/onboarding/interview/draft", {
        method: "POST",
        body: JSON.stringify({ answers }),
      }),
    interviewApply: (draft: InterviewDraft, force = false) =>
      apiFetch<{ applied: boolean }>("/api/v1/onboarding/interview/apply", {
        method: "POST",
        body: JSON.stringify({ ...draft, force }),
      }),
  },
  operator: {
    getCallingProvider: (tenantId: string) =>
      apiFetch<{ tenant_id: string; calling_provider: "telecmi" | "sim_basic"; telecalling_enabled: boolean }>(
        `/api/v1/operator/clients/${tenantId}/calling-provider`
      ),
    updateCallingProvider: (tenantId: string, callingProvider: "telecmi" | "sim_basic") =>
      apiFetch<{ tenant_id: string; calling_provider: "telecmi" | "sim_basic" }>(
        `/api/v1/operator/clients/${tenantId}/calling-provider`,
        {
          method: "PATCH",
          body: JSON.stringify({ calling_provider: callingProvider }),
        }
      ),
    getStaffAttendance: (tenantId: string) =>
      apiFetch<OperatorStaffAttendance>(`/api/v1/operator/clients/${tenantId}/staff-attendance`),
    updateStaffAttendance: (tenantId: string, body: { enabled: boolean; phone_number_id: string | null; owner_whatsapp: string | null }) =>
      apiFetch<Pick<OperatorStaffAttendance, "enabled" | "phone_number_id">>(
        `/api/v1/operator/clients/${tenantId}/staff-attendance`,
        { method: "PATCH", body: JSON.stringify(body) }
      ),
    getOperatorBulkCalls: (tenantId: string) =>
      apiFetch<OperatorBulkCalls>(`/api/v1/operator/clients/${tenantId}/bulk-calls`),
    updateOperatorBulkCalls: (tenantId: string, settings: OperatorBulkCallsSettings) =>
      apiFetch<OperatorBulkCallsSettings & { tenant_id: string; other_clients_on_number: number }>(
        `/api/v1/operator/clients/${tenantId}/bulk-calls`,
        { method: "PATCH", body: JSON.stringify(settings) }
      ),
  },
  callTeams: {
    list: () => apiFetch<CallTeamsResponse>("/api/v1/call-teams"),
    create: (name: string) =>
      apiFetch<{ data: CallTeam }>("/api/v1/call-teams", { method: "POST", body: JSON.stringify({ name }) }),
    rename: (id: string, name: string) =>
      apiFetch<{ data: { id: string; name: string } }>(`/api/v1/call-teams/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ name }),
      }),
    remove: (id: string) => apiFetch<{ ok: boolean }>(`/api/v1/call-teams/${id}`, { method: "DELETE" }),
    setMembers: (id: string, callerIds: string[]) =>
      apiFetch<{ ok: boolean; caller_ids: string[] }>(`/api/v1/call-teams/${id}/members`, {
        method: "PUT",
        body: JSON.stringify({ caller_ids: callerIds }),
      }),
    setLeaders: (id: string, userIds: string[]) =>
      apiFetch<{ ok: boolean; user_ids: string[]; promoted: string[]; note: string | null }>(`/api/v1/call-teams/${id}/leaders`, {
        method: "PUT",
        body: JSON.stringify({ user_ids: userIds }),
      }),
  },
  team: {
    me: () => apiFetch<MyProfile>("/api/v1/team/me"),
    list: () => apiFetch<{ data: TeamMember[]; calling_provider?: "telecmi" | "sim_basic" }>("/api/v1/team/"),
    remove: (userId: string) =>
      apiFetch<{ removed: boolean }>(`/api/v1/team/${userId}`, { method: "DELETE" }),
    attendanceGrid: (params?: { month?: string; from?: string; to?: string }) => {
      const qs = new URLSearchParams();
      if (params?.month) qs.set("month", params.month);
      if (params?.from) qs.set("from", params.from);
      if (params?.to) qs.set("to", params.to);
      const s = qs.toString();
      return apiFetch<{ data: TeamAttendanceGridData }>(`/api/v1/team/attendance${s ? `?${s}` : ""}`);
    },
    attendanceForCaller: (callerId: string, months: number = 4) =>
      apiFetch<{ data: CallerAttendance }>(`/api/v1/team/attendance/${callerId}?months=${months}`),
    markAttendance: (callerId: string, date: string, status: "present" | "absent") =>
      apiFetch<{ data: AttendanceDay }>(`/api/v1/team/attendance/${callerId}`, {
        method: "POST",
        body: JSON.stringify({ date, status }),
      }),
    markHoliday: (date: string) =>
      apiFetch<{ data: { date: string; status: string; caller_count: number } }>("/api/v1/team/attendance/holiday", {
        method: "POST",
        body: JSON.stringify({ date }),
      }),
    updateShiftConfig: (config: { shift_mode: "common" | "individual"; shift_start_hour: number; shift_end_hour: number }) =>
      apiFetch<{ shift_mode: "common" | "individual"; shift_start_hour: number; shift_end_hour: number }>("/api/v1/team/shift-config", {
        method: "PATCH",
        body: JSON.stringify(config),
      }),
    updateCallerShift: (callerId: string, shift_start_hour: number, shift_end_hour: number) =>
      apiFetch<{ data: Caller }>(`/api/v1/team/${callerId}/shift`, {
        method: "PATCH",
        body: JSON.stringify({ shift_start_hour, shift_end_hour }),
      }),
  },
  rbac: {
    permissions: () =>
      apiFetch<{ data: PermissionDef[] }>("/api/v1/rbac/permissions"),
    roles: () =>
      apiFetch<{ data: ClientRole[]; permissions: PermissionDef[]; grid_rows?: { key: string; label: string }[]; costs_owner_only?: boolean; setup_required?: boolean; detail?: string }>("/api/v1/rbac/roles"),
    createRole: (data: { name: string; permissions: string[] }) =>
      apiFetch<ClientRole>("/api/v1/rbac/roles", {
        method: "POST",
        body: JSON.stringify(data),
      }),
    updateRole: (id: string, data: { name: string; permissions: string[] }) =>
      apiFetch<ClientRole>(`/api/v1/rbac/roles/${id}`, {
        method: "PATCH",
        body: JSON.stringify(data),
      }),
    deleteRole: (id: string) =>
      apiFetch<{ deleted: boolean }>(`/api/v1/rbac/roles/${id}`, {
        method: "DELETE",
      }),
    users: () =>
      apiFetch<{ data: RbacUser[]; telecaller_seats?: { limit: number; used: number } }>("/api/v1/rbac/users"),
    createUser: (data: {
      full_name: string;
      email: string;
      role_id: string;
      temporary_password: string;
      phone?: string | null;
      telecmi_agent_id?: string | null;
      telecmi_agent_password?: string | null;
    }) =>
      apiFetch<{ created: boolean; user_id: string; temporary_password: string }>("/api/v1/rbac/users", {
        method: "POST",
        body: JSON.stringify(data),
      }),
    updateUser: (userId: string, data: {
      full_name?: string;
      role_id?: string;
      phone?: string | null;
      telecmi_agent_id?: string | null;
      telecmi_agent_password?: string | null;
    }) =>
      apiFetch<{ updated: boolean }>(`/api/v1/rbac/users/${userId}`, {
        method: "PATCH",
        body: JSON.stringify(data),
      }),
    deleteUser: (userId: string) =>
      apiFetch<{ deleted: boolean }>(`/api/v1/rbac/users/${userId}`, {
        method: "DELETE",
      }),
    auditLog: (params?: { page?: number; limit?: number; date_from?: string; date_to?: string; person?: string; type?: string }) => {
      const qs = new URLSearchParams();
      if (params?.page) qs.set("page", String(params.page));
      if (params?.limit) qs.set("limit", String(params.limit));
      if (params?.date_from) qs.set("date_from", params.date_from);
      if (params?.date_to) qs.set("date_to", params.date_to);
      if (params?.person) qs.set("person", params.person);
      if (params?.type) qs.set("type", params.type);
      const query = qs.toString();
      return apiFetch<{ data: AuditLogEntry[]; total: number; page: number; limit: number; types?: string[] }>(
        `/api/v1/rbac/audit-log${query ? `?${query}` : ""}`,
      );
    },
    resetPassword: (userId: string) =>
      apiFetch<{ temporary_password: string }>(`/api/v1/rbac/users/${userId}/reset-password`, {
        method: "POST",
      }),
    markPasswordResetComplete: () =>
      apiFetch<{ updated: boolean }>("/api/v1/rbac/password-reset-complete", {
        method: "POST",
      }),
  },
  todos: {
    list: async (params?: { start_date?: string; end_date?: string }) => {
      const qs = new URLSearchParams();
      if (params?.start_date) qs.set("start_date", params.start_date);
      if (params?.end_date) qs.set("end_date", params.end_date);
      return apiFetch<Todo[]>(`/api/v1/todos/?${qs}`);
    },
    create: (data: { todo_date: string; content: string }) =>
      apiFetch<Todo>(`/api/v1/todos/`, {
        method: "POST",
        body: JSON.stringify(data),
      }),
    delete: (id: string) =>
      apiFetch<{ success: boolean }>(`/api/v1/todos/${id}`, {
        method: "DELETE",
      }),
    update: (id: string, data: { is_completed?: boolean; content?: string }) =>
      apiFetch<Todo>(`/api/v1/todos/${id}`, {
        method: "PATCH",
        body: JSON.stringify(data),
      }),
  },
  inboundLeads: {
    /** currentAccount: only campaigns from the ad account connected now (the Meta Ads table's scope). */
    campaigns: async (opts?: { currentAccount?: boolean }) => {
      const res = await apiFetch<{ data: { id: string; campaign_name: string; platform: string; created_at?: string; meta_created_at?: string | null }[] }>(
        `/api/v1/inbound-leads/campaigns${opts?.currentAccount ? "?current_account=true" : ""}`
      );
      return res.data || [];
    },
    googleLink: async (campaign: string) => {
      const qs = new URLSearchParams({ campaign });
      return apiFetch<{ link: string; campaign_slug: string; whatsapp_number: string }>(
        `/api/v1/inbound-leads/google-link?${qs}`
      );
    },
    list: async (params?: InboundLeadFilters & { page?: number; limit?: number; sort?: "newest" | "waiting" }) => {
      const qs = inboundQuery(params);
      if (params?.sort) qs.set("sort", params.sort);
      if (params?.page) qs.set("page", String(params.page));
      if (params?.limit) qs.set("limit", String(params.limit));
      return apiFetch<{ data: InboundLead[]; total: number; page: number; limit: number }>(`/api/v1/inbound-leads/?${qs}`);
    },
    summary: async (params?: InboundLeadFilters) =>
      apiFetch<InboundLeadsSummary>(`/api/v1/inbound-leads/summary?${inboundQuery(params)}`),
    /** The What they want and Why lost tabs, over the same filters. */
    insights: (params?: InboundLeadFilters) =>
      apiFetch<InboundInsights>(`/api/v1/inbound-leads/insights?${inboundQuery(params)}`),
    resultLabels: () => apiFetch<InboundResultLabels>("/api/v1/inbound-leads/result-labels"),
    saveResultLabels: (labels: InboundResultLabels) =>
      apiFetch<InboundResultLabels>("/api/v1/inbound-leads/result-labels", { method: "PUT", body: JSON.stringify(labels) }),
    /** Downloads exactly the list on screen. */
    exportCsv: async (params?: InboundLeadFilters) => {
      const qs = inboundQuery(params);
      const headers = await getAuthHeaders();
      const res = await fetch(`${API_URL}/api/v1/inbound-leads/export?${qs}`, { headers });
      if (!res.ok) throw new Error(`Export failed: ${res.status}`);
      const blob = await res.blob();
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "inbound_leads.csv";
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
    },
    adFilters: async () => apiFetch<AdFilterTree>(`/api/v1/inbound-leads/ad-filters`),
    generateAdTrackingCode: async (payload: { ad_creative_id: string; message: string }) =>
      apiFetch<AdTrackingCodeResponse>(
        `/api/v1/inbound-leads/ad-tracking-code`,
        { method: "POST", body: JSON.stringify(payload) },
      ),
    adSyncNow: async () =>
      apiFetch<{
        ok: boolean;
        error: string | null;
        rows_fetched: number;
        whatsapp_rows: number;
        skipped_non_whatsapp: number;
        account_id: string | null;
        written: number;
      }>(
        `/api/v1/inbound-leads/ad-sync-now`,
        { method: "POST" },
      ),
    adPerformance: async (params?: AdPerformanceParams) => {
      const qs = new URLSearchParams();
      if (params?.campaign_id) qs.set("campaign_id", params.campaign_id);
      if (params?.adset_id) qs.set("adset_id", params.adset_id);
      if (params?.ad_creative_id) qs.set("ad_creative_id", params.ad_creative_id);
      if (params?.date_from) qs.set("date_from", params.date_from);
      if (params?.date_to) qs.set("date_to", params.date_to);
      return apiFetch<{ data: AdPerformanceRow[] }>(`/api/v1/inbound-leads/ad-performance?${qs}`);
    },
    /** Meta's de-duplicated reach across these ads; null when Meta can't answer. */
    adPerformanceTotalReach: async (params: { ad_creative_ids: string[]; date_from?: string; date_to?: string }) => {
      const qs = new URLSearchParams({ ad_creative_ids: params.ad_creative_ids.join(",") });
      if (params.date_from) qs.set("date_from", params.date_from);
      if (params.date_to) qs.set("date_to", params.date_to);
      return apiFetch<{ reach: number | null }>(`/api/v1/inbound-leads/ad-performance/total-reach?${qs}`);
    },
    getMetaFieldCatalog: async () =>
      apiFetch<MetaFieldCatalog>(`/api/v1/inbound-leads/meta-ads/field-catalog`),
    getAllMetaAds: async (params: AllAdsParams) => {
      const qs = new URLSearchParams();
      if (params.date_from) qs.set("date_from", params.date_from);
      if (params.date_to) qs.set("date_to", params.date_to);
      if (params.fields.length) qs.set("fields", params.fields.join(","));
      if (params.breakdown) qs.set("breakdown", params.breakdown);
      if (params.refresh) qs.set("refresh", "true");
      return apiFetch<AllAdsResponse>(`/api/v1/inbound-leads/meta-ads/all-ads?${qs}`);
    },
    /** Meta's de-duplicated reach per campaign or ad set ({id: reach}); null when Meta can't answer. */
    getReachByLevel: async (params: { level: "campaign" | "adset"; meta_ad_ids?: string[]; date_from: string; date_to: string }) => {
      const qs = new URLSearchParams({ level: params.level, date_from: params.date_from, date_to: params.date_to });
      if (params.meta_ad_ids) qs.set("meta_ad_ids", params.meta_ad_ids.join(","));
      return apiFetch<{ reach: Record<string, number> | null }>(`/api/v1/inbound-leads/meta-ads/reach-by-level?${qs}`);
    },
    /** De-duplicated reach for the All ads Total row; omit ids for the whole account. */
    getAllAdsTotalReach: async (params: { meta_ad_ids?: string[]; date_from: string; date_to: string }) => {
      const qs = new URLSearchParams({ date_from: params.date_from, date_to: params.date_to });
      if (params.meta_ad_ids) qs.set("meta_ad_ids", params.meta_ad_ids.join(","));
      return apiFetch<{ reach: number | null }>(`/api/v1/inbound-leads/meta-ads/all-ads/total-reach?${qs}`);
    },
    getTrackedAds: async () =>
      apiFetch<{ data: TrackedAd[] }>(`/api/v1/inbound-leads/meta-ads/tracked-ads`),
    setCreativeTracking: async (adCreativeId: string, tracked: boolean) =>
      apiFetch<{ ad_creative_id: string; tracked: boolean }>(
        `/api/v1/inbound-leads/ad-creatives/${encodeURIComponent(adCreativeId)}/tracking`,
        { method: "PATCH", body: JSON.stringify({ tracked }) },
      ),
    getAdBreakdown: async (
      adCreativeId: string,
      params: { breakdown: AdBreakdownKey; date_from?: string; date_to?: string },
    ) => {
      const qs = new URLSearchParams();
      qs.set("breakdown", params.breakdown);
      if (params.date_from) qs.set("date_from", params.date_from);
      if (params.date_to) qs.set("date_to", params.date_to);
      return apiFetch<AdBreakdownResponse>(
        `/api/v1/inbound-leads/ad-creatives/${encodeURIComponent(adCreativeId)}/breakdown?${qs}`,
      );
    },
    getAdPeople: (adCreativeId: string, params: { date_from?: string; date_to?: string }) => {
      const qs = new URLSearchParams();
      if (params.date_from) qs.set("date_from", params.date_from);
      if (params.date_to) qs.set("date_to", params.date_to);
      return apiFetch<{ data: AdPerson[] }>(
        `/api/v1/inbound-leads/ad-creatives/${encodeURIComponent(adCreativeId)}/people?${qs}`,
      );
    },
    /** Every messaging ad, one per Meta ad, for the Inbound leads "which ad" filter. */
    ads: async () => (await apiFetch<{ data: { meta_ad_id: string; name: string }[] }>("/api/v1/inbound-leads/ads")).data ?? [],
    getSyncStart: async () =>
      apiFetch<SyncStartInfo>(`/api/v1/inbound-leads/meta-ads/sync-start`),
    setSyncStart: async (startDate: string) =>
      apiFetch<SyncStartInfo>(
        `/api/v1/inbound-leads/meta-ads/sync-start`,
        { method: "PUT", body: JSON.stringify({ start_date: startDate }) },
      ),
    adPerformanceExportCsv: async (params?: AdPerformanceParams) => {
      const qs = new URLSearchParams();
      if (params?.campaign_id) qs.set("campaign_id", params.campaign_id);
      if (params?.adset_id) qs.set("adset_id", params.adset_id);
      if (params?.ad_creative_id) qs.set("ad_creative_id", params.ad_creative_id);
      if (params?.date_from) qs.set("date_from", params.date_from);
      if (params?.date_to) qs.set("date_to", params.date_to);
      if (params?.delivery_status) qs.set("delivery_status", params.delivery_status);
      const headers = await getAuthHeaders();
      const res = await fetch(`${API_URL}/api/v1/inbound-leads/ad-performance/export?${qs}`, { headers });
      if (!res.ok) throw new Error(`Export failed: ${res.status}`);
      const blob = await res.blob();
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "ad_performance.csv";
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
    },
  },
  templates: {
    list: async () => {
      const res = await apiFetch<{ data: WabaTemplate[] }>("/api/v1/templates/");
      return res.data || [];
    },
    /** "Add English version": the template's words translated; {{n}} kept, button values copied as they are. */
    translate: (data: TemplateTranslateParts & { target?: string }) =>
      apiFetch<TemplateTranslateParts>("/api/v1/templates/translate", { method: "POST", body: JSON.stringify(data) }, 60_000), // server allows the AI call 40s
  },
  autoMessages: {
    setup: () => apiFetch<AutoMessageSetup>("/api/v1/auto-messages/setup"),
    rotateToken: () => apiFetch<AutoMessageSetup>("/api/v1/auto-messages/setup/token", { method: "POST" }),
    events: () => apiFetch<AutoMessageEvents>("/api/v1/auto-messages/events"),
    createEvent: (data: { label: string; description?: string }) =>
      apiFetch<AutoMessageCustomEvent>("/api/v1/auto-messages/events", { method: "POST", body: JSON.stringify(data) }),
    updateEvent: (key: string, data: { label?: string; description?: string }) =>
      apiFetch<AutoMessageCustomEvent>(`/api/v1/auto-messages/events/${encodeURIComponent(key)}`, {
        method: "PATCH",
        body: JSON.stringify(data),
      }),
    deleteEvent: (key: string) =>
      apiFetch<{ deleted: boolean }>(`/api/v1/auto-messages/events/${encodeURIComponent(key)}`, { method: "DELETE" }),
    rules: () => apiFetch<{ rules: AutoMessageRule[] }>("/api/v1/auto-messages/rules"),
    createRule: (data: Omit<AutoMessageRuleRow, "id" | "created_at">) =>
      apiFetch<AutoMessageRuleRow>("/api/v1/auto-messages/rules", { method: "POST", body: JSON.stringify(data) }),
    updateRule: (id: string, data: Partial<Omit<AutoMessageRuleRow, "id" | "created_at" | "event">>) =>
      apiFetch<AutoMessageRuleRow>(`/api/v1/auto-messages/rules/${id}`, { method: "PATCH", body: JSON.stringify(data) }),
    deleteRule: (id: string) =>
      apiFetch<{ deleted: boolean }>(`/api/v1/auto-messages/rules/${id}`, { method: "DELETE" }),
    previewRule: (id: string, phone: string) =>
      apiFetch<AutoMessagePreviewResult>(`/api/v1/auto-messages/rules/${id}/preview`, {
        method: "POST",
        body: JSON.stringify({ phone }),
      }),
    templates: () => apiFetch<{ templates: AutoMessageTemplate[] }>("/api/v1/auto-messages/templates"),
    summary: () => apiFetch<AutoMessageSummary>("/api/v1/auto-messages/summary"),
    sends: (params: { status?: string; event?: string; limit?: number; offset?: number } = {}) => {
      const q = new URLSearchParams();
      if (params.status) q.set("status", params.status);
      if (params.event) q.set("event", params.event);
      q.set("limit", String(params.limit ?? 10));
      q.set("offset", String(params.offset ?? 0));
      return apiFetch<AutoMessageSendsPage>(`/api/v1/auto-messages/sends?${q.toString()}`);
    },
    privateSend: () => apiFetch<PrivateSendStatus>("/api/v1/auto-messages/private-send"),
    sent: (params: { days: 7 | 30; onlyNotSent: boolean; limit?: number; offset?: number }) => {
      const q = new URLSearchParams({
        days: String(params.days),
        only_not_sent: String(params.onlyNotSent),
        limit: String(params.limit ?? 50),
        offset: String(params.offset ?? 0),
      });
      return apiFetch<AutoMessageSentPage>(`/api/v1/auto-messages/sent?${q.toString()}`);
    },
  },
  /** Purchases & suppliers (backend routes/purchases.py). */
  purchases: {
    options: () => apiFetch<PurchaseOptions>("/api/v1/purchases/options"),
    orders: () => apiFetch<PurchaseOrdersView>("/api/v1/purchases/orders"),
    suggestions: () => apiFetch<{ data: ReorderSuggestion[] }>("/api/v1/purchases/suggestions"),
    order: (id: string) => apiFetch<PurchaseOrder>(`/api/v1/purchases/orders/${encodeURIComponent(id)}`),
    saveOrder: (body: PurchaseOrderInput, id?: string) =>
      apiFetch<PurchaseOrder>(id ? `/api/v1/purchases/orders/${encodeURIComponent(id)}` : "/api/v1/purchases/orders",
        { method: id ? "PUT" : "POST", body: JSON.stringify(body) }),
    sendOrder: (id: string) =>
      apiFetch<PurchaseSendResult>(`/api/v1/purchases/orders/${encodeURIComponent(id)}/send`, { method: "POST" }, 60_000),
    cancelOrder: (id: string) =>
      apiFetch<{ cancelled: boolean }>(`/api/v1/purchases/orders/${encodeURIComponent(id)}/cancel`, { method: "POST" }),
    remindOrder: (id: string) =>
      apiFetch<{ text: string; share_url: string | null }>(`/api/v1/purchases/orders/${encodeURIComponent(id)}/remind`),
    submitTemplate: () =>
      apiFetch<{ template_status: string }>("/api/v1/purchases/whatsapp-setup", { method: "POST" }, 60_000),
    stockIn: (body: StockInInput) =>
      apiFetch<StockInResult>("/api/v1/purchases/stock-in", { method: "POST", body: JSON.stringify(body) }, 60_000),
    stockIns: () => apiFetch<{ data: StockInRow[] }>("/api/v1/purchases/stock-in"),
    readBill: (file: File) => {
      const fd = new FormData();
      fd.append("file", file);
      return smsMultipart<BillRead>("/api/v1/purchases/stock-in/read-bill", fd);
    },
    suppliers: () => apiFetch<SuppliersView>("/api/v1/purchases/suppliers"),
    saveSupplier: (body: SupplierInput, id?: string) =>
      apiFetch<Supplier>(id ? `/api/v1/purchases/suppliers/${encodeURIComponent(id)}` : "/api/v1/purchases/suppliers",
        { method: id ? "PUT" : "POST", body: JSON.stringify(body) }),
    recordPayment: (id: string, body: { amount_paise: number; method: SupplierPayMethod; paid_on?: string; note?: string }) =>
      apiFetch<unknown>(`/api/v1/purchases/suppliers/${encodeURIComponent(id)}/payments`, { method: "POST", body: JSON.stringify(body) }),
    reorder: (id: string) =>
      apiFetch<{ text: string; share_url: string | null; items: number }>(`/api/v1/purchases/suppliers/${encodeURIComponent(id)}/reorder`),
    registerCsvPath: (month: string) => `/api/v1/purchases/register.csv?month=${encodeURIComponent(month)}`,
  },
  /** Catalogue → Forms: WhatsApp Forms (backend routes/whatsapp_form_designs.py). */
  whatsappForms: {
    /** Is WhatsApp Forms switched on, and the Services form's state (Services read permission). */
    status: () => apiFetch<WaFormVersionStatus & { available: boolean }>("/api/v1/settings/intake-config/form-status"),
    setup: () => apiFetch<WaFormSetup>("/api/v1/whatsapp-forms/setup"),
    list: () => apiFetch<WaFormList>("/api/v1/whatsapp-forms/forms"),
    create: (body: { starter: string | null; language: WaFormLanguage; name?: string }) =>
      apiFetch<WaFormDesign>("/api/v1/whatsapp-forms/forms", { method: "POST", body: JSON.stringify(body) }),
    get: (id: string) => apiFetch<WaFormDesign>(`/api/v1/whatsapp-forms/forms/${encodeURIComponent(id)}`),
    save: (id: string, body: { name: string; language: WaFormLanguage; fields: WaFormField[]; texts: Record<string, string>; triggers: WaFormTriggers; settings: WaFormSettings }) =>
      apiFetch<WaFormDesign>(`/api/v1/whatsapp-forms/forms/${encodeURIComponent(id)}`, { method: "PUT", body: JSON.stringify(body) }),
    publish: (id: string) =>
      apiFetch<WaFormDesign>(`/api/v1/whatsapp-forms/forms/${encodeURIComponent(id)}/publish`, { method: "POST" }, 90_000),
    archive: (id: string) =>
      apiFetch<{ archived: boolean }>(`/api/v1/whatsapp-forms/forms/${encodeURIComponent(id)}`, { method: "DELETE" }),
    /** id "services" = the Services form's answers. */
    responses: (id: string, page: number, limit = 50) =>
      apiFetch<WaFormResponses>(`/api/v1/whatsapp-forms/forms/${encodeURIComponent(id)}/responses?page=${page}&limit=${limit}`),
    responsesCsvPath: (id: string) => `/api/v1/whatsapp-forms/forms/${encodeURIComponent(id)}/responses.csv`,
    leadAnswers: (leadId: string) =>
      apiFetch<{ available: boolean; data: WaLeadFormAnswer[] }>(`/api/v1/whatsapp-forms/leads/${encodeURIComponent(leadId)}/answers`),
    sendable: () => apiFetch<{ available: boolean; data: { id: string; name: string }[] }>("/api/v1/whatsapp-forms/sendable"),
    /** Forms a template's "Open form" button can open (templates.manage). */
    templateForms: () => apiFetch<{ available: boolean; data: { id: string; name: string }[] }>("/api/v1/whatsapp-forms/template-forms"),
    reachOptions: () => apiFetch<{ ads: { id: string; name: string; status: string | null }[]; templates: string[] }>("/api/v1/whatsapp-forms/reach-options"),
    send: (id: string, leadId: string) =>
      apiFetch<{ sent: boolean; message_id: string | null }>(`/api/v1/whatsapp-forms/forms/${encodeURIComponent(id)}/send`, {
        method: "POST", body: JSON.stringify({ lead_id: leadId }),
      }),
  },
  instantForms: {
    status: () => apiFetch<InstantFormsStatus>("/api/v1/instant-forms/status"),
    /** Subscribe the Page to new leads, copy its forms, import past leads in the background. */
    connect: () => apiFetch<{ forms: number; importing: boolean }>("/api/v1/instant-forms/connect", { method: "POST" }),
    /** Re-read the forms and pick up any lead from the last two days. */
    sync: () => apiFetch<{ forms: number }>("/api/v1/instant-forms/sync", { method: "POST" }),
    overview: (range: InstantFormRange) =>
      apiFetch<InstantFormsOverview>(`/api/v1/instant-forms/overview${instantFormsQuery(range)}`),
    form: (formId: string, range: InstantFormRange) =>
      apiFetch<InstantFormDetail>(`/api/v1/instant-forms/forms/${encodeURIComponent(formId)}${instantFormsQuery(range)}`),
    leads: (formId: string, params: InstantFormRange & { search?: string; page?: number; limit?: number }) =>
      apiFetch<InstantFormLeadsResponse>(
        `/api/v1/instant-forms/forms/${encodeURIComponent(formId)}/leads${instantFormsQuery(params)}`,
      ),
    templates: () => apiFetch<{ data: InstantFormTemplateOption[] }>("/api/v1/instant-forms/templates"),
    /** Send the ready-made hello message to WhatsApp for approval (does nothing if it is already there). */
    setupHello: () =>
      apiFetch<{ hello_template: InstantFormHello }>("/api/v1/instant-forms/hello-template", { method: "POST" }),
    /** Turn the ready-made hello on or off for one form (it only goes to forms with no template of their own). */
    setAutoHello: (formId: string, autoHello: boolean) =>
      apiFetch<{ form_id: string; auto_hello: boolean }>(
        `/api/v1/instant-forms/forms/${encodeURIComponent(formId)}`,
        { method: "PATCH", body: JSON.stringify({ auto_hello: autoHello }) },
      ),
    setTemplate: (
      formId: string, templateId: string | null, variables: InstantFormVariable[], audience: InstantFormAudience,
    ) =>
      apiFetch<{ template_id: string | null; template_variables: InstantFormVariable[]; template_audience: InstantFormAudience }>(
        `/api/v1/instant-forms/forms/${encodeURIComponent(formId)}/template`,
        { method: "PUT", body: JSON.stringify({ template_id: templateId, variables, audience }) },
      ),
    /** Send, or retry, the form's template to one lead. */
    sendTemplate: (rowId: string) =>
      apiFetch<{ status: string; template_status: InstantFormTemplateStatus; template_error: string | null }>(
        `/api/v1/instant-forms/leads/${encodeURIComponent(rowId)}/send-template`,
        { method: "POST" },
      ),
    /** Every lead on the form, read live from Meta, saved as a CSV laid out like Ads Manager's. */
    downloadFormLeads: (formId: string, formName: string) =>
      downloadCsv(
        `/api/v1/instant-forms/forms/${encodeURIComponent(formId)}/download`,
        `${formName.replace(/[\\/:*?"<>|]/g, "_").trim() || "form"}_Leads_${new Date().toISOString().slice(0, 10)}.csv`,
      ),
    /** Leads from these ads in the chosen dates, read live from Meta. */
    downloadAdLeads: (adIds: string[], range: { date_from: string; date_to: string }) =>
      downloadCsv(
        `/api/v1/instant-forms/ads/download?${new URLSearchParams({ ad_ids: adIds.join(","), ...range })}`,
        `leads_${range.date_from}_${range.date_to}.csv`,
      ),
  },
  expenses: {
    month: (month?: string) => apiFetch<ExpensesMonth>(`/api/v1/expenses${month ? `?month=${encodeURIComponent(month)}` : ""}`),
    excelPath: (month: string) => `/api/v1/expenses/excel?month=${encodeURIComponent(month)}`,
    add: (body: { amount_paise: number; category: ExpenseCategory; method: ExpenseMethod; label?: string; day?: string }) =>
      apiFetch<Expense>(`/api/v1/expenses`, { method: "POST", body: JSON.stringify(body) }),
    remove: (id: string) => apiFetch<{ ok: boolean }>(`/api/v1/expenses/${encodeURIComponent(id)}`, { method: "DELETE" }),
    attachBill: (id: string, file: File) => {
      const fd = new FormData();
      fd.append("file", file);
      return smsMultipart<{ ok: boolean }>(`/api/v1/expenses/${encodeURIComponent(id)}/bill`, fd);
    },
    billUrl: (id: string) => apiFetch<{ url: string }>(`/api/v1/expenses/${encodeURIComponent(id)}/bill`),
    saveRepeat: (body: Omit<ExpenseRepeat, "id">, id?: string) =>
      apiFetch<ExpenseRepeat>(`/api/v1/expenses/repeats${id ? `/${encodeURIComponent(id)}` : ""}`, { method: id ? "PUT" : "POST", body: JSON.stringify(body) }),
  },
  marketplace: {
    status: () => apiFetch<Record<"indiamart" | "justdial", MarketplaceStatus>>("/api/v1/marketplace/status"),
    getWelcomeTemplate: () => apiFetch<{ template_id: string | null }>("/api/v1/marketplace/welcome-template"),
    setWelcomeTemplate: (templateId: string | null) =>
      apiFetch<{ template_id: string | null }>("/api/v1/marketplace/welcome-template", {
        method: "PUT",
        body: JSON.stringify({ template_id: templateId ?? "" }),
      }),
  },
  notifications: {
    list: () => apiFetch<{ data: AppNotification[] }>("/api/v1/notifications"),
    pool: () => apiFetch<{ data: PoolItem[] }>("/api/v1/notifications/pool"),
    markRead: (id: string) =>
      apiFetch<{ success: boolean; data: AppNotification }>(`/api/v1/notifications/${id}/read`, {
        method: "PATCH",
      }),
    markAllRead: () =>
      apiFetch<{ success: boolean }>("/api/v1/notifications/read", {
        method: "PATCH",
      }),
    getConfig: () => apiFetch<NotificationConfig>("/api/v1/notifications/config"),
    saveConfig: (config: NotificationConfig) =>
      apiFetch<NotificationConfig>("/api/v1/notifications/config", {
        method: "PUT",
        body: JSON.stringify(config),
      }),
  },
  push: {
    publicKey: () => apiFetch<{ public_key: string | null }>("/api/v1/push/public-key"),
    status: () => apiFetch<{ supported_by_server: boolean; public_key_configured: boolean; private_key_configured: boolean; subscription_count: number }>("/api/v1/push/status"),
    saveSubscription: (subscription: PushSubscriptionJSON) =>
      apiFetch<{ saved: boolean }>("/api/v1/push/subscriptions", {
        method: "POST",
        body: JSON.stringify(subscription),
      }),
    deleteSubscription: (endpoint: string) =>
      apiFetch<{ deleted: boolean }>(`/api/v1/push/subscriptions?endpoint=${encodeURIComponent(endpoint)}`, {
        method: "DELETE",
      }),
  },
  chats: {
    seen: (leadId: string) =>
      apiFetch<{ seen: boolean }>(`/api/v1/chats/${leadId}/seen`, { method: "POST" }),
    book: (leadId: string, data: { booked_for?: string | null; note?: string | null; send_confirmation?: boolean }) =>
      apiFetch<Lead & { confirmation?: { sent: boolean; reason: string } }>(`/api/v1/chats/${leadId}/booking`, { method: "PUT", body: JSON.stringify(data) }),
    /** Mark Booked: the visit time the customer gave in the chat. */
    visitGuess: (leadId: string) =>
      apiFetch<{ at: string | null; quote: string | null }>(`/api/v1/chats/${leadId}/visit-guess`),
    cancelBooking: (leadId: string) =>
      apiFetch<Lead>(`/api/v1/chats/${leadId}/booking`, { method: "DELETE" }),
    notBuying: (leadId: string, reason: string) =>
      apiFetch<Lead>(`/api/v1/chats/${leadId}/not-buying`, { method: "PUT", body: JSON.stringify({ reason }) }),
    undoNotBuying: (leadId: string) =>
      apiFetch<Lead>(`/api/v1/chats/${leadId}/not-buying`, { method: "DELETE" }),
    teachSuggestion: (leadId: string) =>
      apiFetch<{ suggestion: { when: string; say: string } | null }>(`/api/v1/chats/${leadId}/teach-suggestion`),
    teach: (when: string, say: string) =>
      apiFetch<{ saved: boolean; line: string }>(`/api/v1/chats/teach`, {
        method: "POST",
        body: JSON.stringify({ when, say }),
      }),
  },
  /** Anril Setup > Teach & offers (backend routes/ai_teach.py). */
  situations: {
    list: () => apiFetch<SituationList>(`/api/v1/situations/`),
    create: (body: { when: string; do: string; business_line_id?: string | null }) =>
      apiFetch<SituationCard>(`/api/v1/situations/`, { method: "POST", body: JSON.stringify(body) }),
    /** Reads pasted WHEN:/DO: blocks and says what would be saved. Saves nothing. */
    parse: (text: string) =>
      apiFetch<{ cards: { when: string; do: string }[]; problems: SituationProblem[] }>(`/api/v1/situations/parse`, {
        method: "POST",
        body: JSON.stringify({ text }),
      }),
    bulk: (text: string, businessLineId?: string | null) =>
      apiFetch<{ saved: number; problems: SituationProblem[] }>(`/api/v1/situations/bulk`, {
        method: "POST",
        body: JSON.stringify({ text, business_line_id: businessLineId ?? null }),
      }),
    /** Send only the fields that change; business_line_id (null = Shared) moves the card. */
    update: (id: string, body: { when?: string; do?: string; business_line_id?: string | null }) =>
      apiFetch<SituationCard>(`/api/v1/situations/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
    remove: (id: string) => apiFetch<{ deleted: boolean }>(`/api/v1/situations/${id}`, { method: "DELETE" }),
    versions: (itemId: string) =>
      apiFetch<SituationVersion[]>(`/api/v1/situations/versions?item_id=${encodeURIComponent(itemId)}`),
    restore: (versionId: string) =>
      apiFetch<SituationCard>(`/api/v1/situations/versions/${versionId}/restore`, { method: "POST" }),
  },
  aiTeach: {
    items: (kind?: TeachKind) =>
      apiFetch<TeachItem[]>(`/api/v1/ai-teach/items${kind ? `?kind=${kind}` : ""}`),
    addItem: (body: { kind: TeachKind; prompt: string; reply: string; source?: "couldnt_answer"; business_line_id?: string | null }) =>
      apiFetch<TeachItem>("/api/v1/ai-teach/items", { method: "POST", body: JSON.stringify(body) }),
    saveItem: (id: string, body: { prompt?: string; reply?: string; business_line_id?: string | null }) =>
      apiFetch<TeachItem>(`/api/v1/ai-teach/items/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(body) }),
    deleteItem: (id: string) =>
      apiFetch<{ deleted: boolean }>(`/api/v1/ai-teach/items/${encodeURIComponent(id)}`, { method: "DELETE" }),
    /** Save one AI reply as a style example ("Like" in Chats). Owner or Knowledge Base access. */
    like: (messageId: string) =>
      apiFetch<TeachItem>("/api/v1/ai-teach/liked", { method: "POST", body: JSON.stringify({ message_id: messageId }) }),
    unlike: (messageId: string) =>
      apiFetch<{ deleted: boolean }>(`/api/v1/ai-teach/liked/${encodeURIComponent(messageId)}`, { method: "DELETE" }),
    likedMarks: (messageIds: string[]) =>
      apiFetch<{ liked: string[] }>(
        `/api/v1/ai-teach/liked/marks?message_ids=${messageIds.map(encodeURIComponent).join(",")}`,
      ),
    offers: () => apiFetch<TeachOffer[]>("/api/v1/ai-teach/offers"),
    addOffer: (body: TeachOfferInput) =>
      apiFetch<TeachOffer>("/api/v1/ai-teach/offers", { method: "POST", body: JSON.stringify(body) }),
    saveOffer: (id: string, body: Partial<TeachOfferInput>) =>
      apiFetch<TeachOffer>(`/api/v1/ai-teach/offers/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(body) }),
    endOffer: (id: string) =>
      apiFetch<{ ended: boolean; deleted: boolean }>(`/api/v1/ai-teach/offers/${encodeURIComponent(id)}/end`, { method: "POST" }),
    deleteOffer: (id: string) =>
      apiFetch<{ deleted: boolean }>(`/api/v1/ai-teach/offers/${encodeURIComponent(id)}`, { method: "DELETE" }),
  },
  chatHandovers: {
    count: (todayOnly?: boolean) =>
      apiFetch<{ count: number }>(
        `/api/v1/chat-handovers/count${todayOnly ? "?today_only=true" : ""}`
      ),
    assign: (handoverId: string, callerId: string) =>
      apiFetch<{ assigned: boolean }>(`/api/v1/chat-handovers/${handoverId}/assign`, {
        method: "PATCH",
        body: JSON.stringify({ caller_id: callerId }),
      }),
  },
  orders: {
    list: (params: { chip?: OrderChip; channel?: "all" | "online" | "store"; days?: number; q?: string } = {}) => {
      const qs = new URLSearchParams();
      if (params.chip) qs.set("chip", params.chip);
      if (params.channel) qs.set("channel", params.channel);
      if (params.days != null) qs.set("days", String(params.days));
      if (params.q) qs.set("q", params.q);
      return apiFetch<OrdersPage>(`/api/v1/orders?${qs}`);
    },
    get: (id: string) => apiFetch<OrderDetail>(`/api/v1/orders/${encodeURIComponent(id)}`),
    billOptions: () => apiFetch<NewBillOptions>("/api/v1/orders/new-bill/options"),
    findCustomer: (phone: string) =>
      apiFetch<{ found: boolean; lead_id?: string; name?: string | null; orders?: number; unpaid_orders?: number; unpaid_order_id?: string | null;
        unpaid_balance_paise?: number; unpaid_order_label?: string | null;
        handled_by?: string | null; total_spent_paise?: number }>(
        `/api/v1/orders/customer?phone=${encodeURIComponent(phone)}`,
      ),
    createBill: (body: NewBillInput) =>
      apiFetch<NewBillResult>("/api/v1/orders/bills", { method: "POST", body: JSON.stringify(body) }),
    waitlist: (body: { catalog_item_id: string; variant_id?: string | null; phone: string; name?: string }) =>
      apiFetch<unknown>("/api/v1/orders/waitlist", { method: "POST", body: JSON.stringify(body) }),
    addPayment: (id: string, body: { amount_paise: number; method: "cash" | "upi" | "card" | "bank_transfer" | "other"; note?: string }) =>
      apiFetch<{ order: OrderDetail; paid_in_full: boolean; stock_warnings: { name: string; available: number | null }[] }>(
        `/api/v1/orders/${encodeURIComponent(id)}/payments`, { method: "POST", body: JSON.stringify(body) },
      ),
    payLink: (id: string) =>
      apiFetch<OrderSendResult & { payment_link: string }>(`/api/v1/orders/${encodeURIComponent(id)}/pay-link`, { method: "POST" }),
    remind: (id: string) =>
      apiFetch<OrderSendResult & { payment_link: string }>(`/api/v1/orders/${encodeURIComponent(id)}/remind`, { method: "POST" }),
    remindAll: (body: { channel: "all" | "online" | "store"; days: number; state: "waiting" | "advance"; dry_run: boolean }) =>
      apiFetch<RemindAllResult>("/api/v1/orders/remind-all", { method: "POST", body: JSON.stringify(body) }),
    /** `stage` (with action "working") moves the order to that named work stage. */
    delivery: (id: string, body: { action: "working" | "ready" | "shipped" | "delivered"; stage?: string; handover?: "pickup" | "courier"; courier?: string; tracking_id?: string; tell_customer?: boolean }) =>
      apiFetch<{ message: OrderMessageResult | null; order: OrderDetail }>(
        `/api/v1/orders/${encodeURIComponent(id)}/delivery`, { method: "POST", body: JSON.stringify(body) },
      ),
    /** Move the promised date (YYYY-MM-DD). Later than before can start the journey "An order's date is moved later". */
    changeReadyBy: (id: string, readyBy: string) =>
      apiFetch<{ ready_by: string }>(`/api/v1/orders/${encodeURIComponent(id)}/ready-by`, { method: "POST", body: JSON.stringify({ ready_by: readyBy }) }),
    setHandover: (id: string, handover: "pickup" | "courier") =>
      apiFetch<OrderDetail>(`/api/v1/orders/${encodeURIComponent(id)}/handover`, { method: "PATCH", body: JSON.stringify({ handover }) }),
    send: (id: string, kind: "bill" | "ready" | "shipped" | "delivered") =>
      apiFetch<OrderSendResult>(`/api/v1/orders/${encodeURIComponent(id)}/send`, { method: "POST", body: JSON.stringify({ kind }) }),
    shared: (id: string, kind: OrderMessageKind, text: string) =>
      apiFetch<OrderDetail>(`/api/v1/orders/${encodeURIComponent(id)}/shared`, { method: "POST", body: JSON.stringify({ kind, text }) }),
    whatsappSetup: () => apiFetch<OrderTemplatesSetup>("/api/v1/orders/whatsapp-setup"),
    advanceRule: () => apiFetch<AdvanceRule>("/api/v1/orders/advance-rule"),
    advanceOptions: () => apiFetch<{ staff_can_change: boolean; ai_pay_full: boolean }>("/api/v1/orders/advance-options"),
    saveAdvanceRule: (rule: AdvanceRule) =>
      apiFetch<AdvanceRule>("/api/v1/orders/advance-rule", { method: "PUT", body: JSON.stringify(rule) }),
    createQuote: (body: NewQuoteInput) =>
      apiFetch<{ order: OrderDetail; message: OrderMessageResult | null }>("/api/v1/orders/quotes", { method: "POST", body: JSON.stringify(body) }),
    sendQuote: (id: string) =>
      apiFetch<OrderSendResult>(`/api/v1/orders/${encodeURIComponent(id)}/send-quote`, { method: "POST" }),
    settings: () => apiFetch<OrderSettings>("/api/v1/orders/settings"),
    saveSettings: (body: Omit<OrderSettings, "working_label">) =>
      apiFetch<OrderSettings>("/api/v1/orders/settings", { method: "PUT", body: JSON.stringify(body) }),
    dayClosing: (day?: string) => apiFetch<DayClosing>(`/api/v1/orders/day-closing${day ? `?day=${day}` : ""}`),
    addCashExpense: (body: { day?: string; label: string; amount_paise: number; spent_by?: string }) =>
      apiFetch<DayClosing>("/api/v1/orders/day-closing/expenses", { method: "POST", body: JSON.stringify(body) }),
    deleteCashExpense: (id: string, day?: string) =>
      apiFetch<DayClosing>(`/api/v1/orders/day-closing/expenses/${encodeURIComponent(id)}${day ? `?day=${day}` : ""}`, { method: "DELETE" }),
    closeDay: (body: { day?: string; opening_paise: number; counted_paise: number; note?: string }) =>
      apiFetch<DayClosing & { difference_paise: number }>("/api/v1/orders/day-closing/close", { method: "POST", body: JSON.stringify(body) }),
    dayClosingExportPath: (day: string) => `/api/v1/orders/day-closing/export?day=${day}`,
    refund: (id: string, body: { mode: "cancel" | "full" | "part"; amount_paise?: number; method?: RefundMethod; reason: string; items?: { deal_item_id: string; qty: number }[] }) =>
      apiFetch<{ order: OrderDetail; message: OrderMessageResult | null; cancelled: boolean; credit_note: string | null; short_paise: number }>(
        `/api/v1/orders/${encodeURIComponent(id)}/refund`, { method: "POST", body: JSON.stringify(body) },
      ),
    submitTemplates: () =>
      apiFetch<OrderTemplatesSetup & { problems: string[] }>("/api/v1/orders/whatsapp-setup", { method: "POST" }),
    /** WhatsApp shop COD order: the customer said yes on the phone. 409 when it can't be confirmed now. */
    codConfirm: (id: string) =>
      apiFetch<{ confirmed: boolean }>(`/api/v1/orders/${encodeURIComponent(id)}/cod-confirm`, { method: "POST" }),
    /** Accept orders first: chat orders waiting for the business, soonest deadline first. */
    requests: () => apiFetch<{ requests: OrderRequest[] }>("/api/v1/orders/requests"),
    /** 404 = not this business's; 409 = already answered or the wait ran out. */
    decideRequest: (id: string, accept: boolean) =>
      apiFetch<{ status: "accepted" | "declined"; told: boolean }>(
        `/api/v1/orders/requests/${encodeURIComponent(id)}/${accept ? "accept" : "decline"}`, { method: "POST" }),
  },
  deals: {
    list: (
      filters: DealFilters = {},
      opts: { sort?: DealSort; dir?: "asc" | "desc"; page?: number; limit?: number } = {}
    ) => {
      const search = dealFilterParams(filters);
      if (filters.stage) search.set("stage", filters.stage);
      if (opts.sort) search.set("sort", opts.sort);
      if (opts.dir) search.set("dir", opts.dir);
      if (opts.page) search.set("page", String(opts.page));
      search.set("limit", String(opts.limit ?? 50));
      return apiFetch<DealListPage>(`/api/v1/deals?${search}`);
    },
    summary: (filters: Omit<DealFilters, "stage"> = {}) =>
      apiFetch<DealSummaryStats>(`/api/v1/deals/summary?${dealFilterParams(filters)}`),
    get: (dealId: string) => apiFetch<Deal>(`/api/v1/deals/${dealId}`),
    recordPaymentOptions: (leadId: string) =>
      apiFetch<{ prices_include_gst: boolean; gstin_set: boolean; gst_registered?: boolean; suggested_item_ids: string[]; next_order_label?: string | null }>(
        `/api/v1/deals/record-payment/options?lead_id=${encodeURIComponent(leadId)}`
      ),
    recordPayment: (payload: {
      lead_id: string;
      method: "link" | "cash" | "upi" | "card";
      amount_paise: number;
      item_ids: string[];
      sold_by: string | null;
      /** After a paid-now record, send the order's bill on WhatsApp. Registered-GST shops only. */
      send_gst_invoice?: boolean;
    }) =>
      apiFetch<DealMutationResult>("/api/v1/deals/record-payment", {
        method: "POST",
        body: JSON.stringify(payload),
      }),
    create: (payload: NewDealPayload) =>
      apiFetch<DealMutationResult>("/api/v1/deals", {
        method: "POST",
        body: JSON.stringify(payload),
      }),
    updateStage: (
      dealId: string,
      data: { stage: "won" | "lost"; payment_method?: PaymentMethod; lost_reason?: string }
    ) =>
      apiFetch<DealMutationResult>(`/api/v1/deals/${dealId}/stage`, {
        method: "PATCH",
        body: JSON.stringify(data),
      }),
    sendLink: (dealId: string) =>
      apiFetch<{ payment_link: string | null; message_sent: boolean }>(`/api/v1/deals/${dealId}/send-link`, {
        method: "POST",
      }),
    byLead: async (leadId: string) => {
      const res = await apiFetch<{ data: DealSummary[] }>(`/api/v1/deals/by-lead/${leadId}`);
      return res.data || [];
    },
    stats: (month: string, sources?: DealSource[]) =>
      apiFetch<DealStats>(
        `/api/v1/deals/stats?month=${encodeURIComponent(month)}${
          sources && sources.length > 0 ? `&source=${encodeURIComponent(sources.join(","))}` : ""
        }`
      ),
    activeMonths: () => apiFetch<{ months: string[] }>("/api/v1/deals/active-months"),
    // Downloaded with a raw fetch + blob (auth header needed), same as intake.csvPath.
    exportPath: (month: string, format: "xlsx" | "csv" = "xlsx") =>
      `/api/v1/deals/export?month=${encodeURIComponent(month)}&format=${format}`,
  },

  businessProfile: {
    get: () => apiFetch<BusinessProfile>("/api/v1/business-details"),
    save: (data: BusinessProfile) =>
      apiFetch<BusinessProfile>("/api/v1/business-details", {
        method: "PUT",
        body: JSON.stringify(data),
      }),
  },

  intake: {
    listSessions: (params: {
      status: IntakeStatus | "all";
      packageKey?: string;
      q?: string;
      cursor?: string;
    }) => {
      const search = new URLSearchParams({ status: params.status, limit: "50" });
      if (params.packageKey) search.set("package", params.packageKey);
      if (params.q) search.set("q", params.q);
      if (params.cursor) search.set("cursor", params.cursor);
      return apiFetch<IntakePage>(`/api/v1/intake/sessions?${search}`);
    },
    changePackage: (sessionId: string, packageKey: string) =>
      apiFetch<IntakeSession>(`/api/v1/intake/sessions/${sessionId}/package`, {
        method: "PATCH",
        body: JSON.stringify({ package_key: packageKey }),
      }),
    stats: () => apiFetch<IntakeStats>("/api/v1/intake/stats"),
    csvPath: (params: { status: IntakeStatus | "all"; packageKey?: string; q?: string }) => {
      const search = new URLSearchParams({ status: params.status });
      if (params.packageKey) search.set("package", params.packageKey);
      if (params.q) search.set("q", params.q);
      return `/api/v1/intake/sessions.csv?${search}`;
    },
  },
};

export interface Todo {
  id: string;
  todo_date: string;
  content: string;
  is_completed: boolean;
  created_at: string;
  updated_at: string;
}

/** Result of a lead, the same order as Chats: Came / Paid > Lost > Booked > none. */
export type InboundResult = "none" | "booked" | "paid" | "lost";

export interface InboundLead {
  id: string;
  phone: string;
  name: string;
  source: string;
  origin: string;
  channel_label: string;
  score: number;
  segment: string;
  segment_label: string;
  created_at: string;
  ad_campaign_id: string | null;
  campaign_name: string;
  ad_name: string | null;
  /** Their first message (for an ad lead, the pre-filled text). */
  keyword: string;
  /** From a form (Instant form, IndiaMART, JustDial) only; chat leads have none yet. */
  business: string | null;
  city: string | null;
  /** What they want: saved by Anril AI from the chat, or a form answer. */
  wants?: string | null;
  /** They said stop: offers and campaign templates skip them. */
  opted_out?: boolean;
  last_message: { content: string | null; direction: "inbound" | "outbound"; at: string; ai: boolean } | null;
  /** Set when their message is the latest one (nobody has answered it). */
  waiting_since: string | null;
  result: InboundResult;
  booked_for: string | null;
  lost_reason: string | null;
  /** Anril marked it "Lost · stopped replying" by itself; Undo is offered. */
  lost_auto: boolean;
  /** Their last message, for the 24-hour free-reply window. */
  last_inbound_at: string | null;
  /** The newest won or waiting-for-payment order, for "Open order". */
  order: { id: string; number: number | null; stage: "won" | "awaiting_payment"; total_paise: number } | null;
  handled_by: { kind: "person" | "ai" | "nobody"; name: string | null; needs_you: boolean };
}

/** Filters shared by the Inbound leads list, its counts and the download. */
export interface InboundLeadFilters {
  origin?: "organic" | "ad";
  segment?: string;
  result?: InboundResult;
  waiting?: boolean;
  search?: string;
  /** One Meta ad: the people who messaged from it. */
  meta_ad_id?: string;
  source?: string;
  date_from?: string;
  date_to?: string;
  /** A customer tag (Customers > tags). */
  tag?: string;
}

/** The owner's names for the result steps (defaults: Booked / Came / Paid / Lost). */
export interface InboundResultLabels {
  booked: string;
  paid: string;
  lost: string;
}

export interface InboundLeadsSummary {
  total: number;
  segments: Record<"A" | "B" | "C" | "D", number>;
  results: Record<"booked" | "paid" | "lost", number>;
  waiting: number;
  booked_or_paid: number;
}

export interface InboundInsights {
  wants: { text: string; count: number; hot: number }[];
  with_wants: number;
  lost: { text: string; count: number }[];
  lost_total: number;
}

function inboundQuery(f?: InboundLeadFilters): URLSearchParams {
  const qs = new URLSearchParams();
  if (!f) return qs;
  if (f.origin) qs.set("origin", f.origin);
  if (f.segment) qs.set("segment", f.segment);
  if (f.result) qs.set("result", f.result);
  if (f.waiting) qs.set("waiting", "true");
  if (f.search) qs.set("search", f.search);
  if (f.meta_ad_id) qs.set("meta_ad_id", f.meta_ad_id);
  if (f.source) qs.set("source", f.source);
  if (f.date_from) qs.set("date_from", f.date_from);
  if (f.date_to) qs.set("date_to", f.date_to);
  if (f.tag) qs.set("tag", f.tag);
  return qs;
}

export interface AdPerformanceRow {
  ad_creative_id: string;
  creative_label: string;
  meta_ad_id: string;
  meta_ad_account_id: string;
  adset_id: string | null;
  adset_name: string | null;
  campaign_id: string | null;
  /** Meta's campaign id: the Campaigns view groups by it. */
  meta_campaign_id?: string | null;
  campaign_name: string;
  /** The ad's own Meta effective_status (ACTIVE / PAUSED / DELETED / ...), falling
   * back to the campaign's or ad set's for rows synced before it was tracked. */
  delivery_status: string | null;
  /** Last day the ad was shown (YYYY-MM-DD), any date range. Sent for ACTIVE ads only; null there = never delivered. */
  last_delivery_date?: string | null;
  /** When the campaign was created in Meta Ads Manager; null until the next sync stores it. */
  campaign_created_at?: string | null;
  last_significant_edit?: string | null;
  schedule_start?: string | null;
  schedule_end?: string | null;
  /** Meta destination type (WHATSAPP, MESSENGER, INSTAGRAM_DIRECT, WEBSITE, ON_AD, ...). */
  destination_type?: string | null;
  /** True when the ad opens more than one chat app (e.g. WhatsApp plus Messenger). */
  is_multi_destination?: boolean;
  /** Chat apps this ad opens, in order: "whatsapp", "instagram", "messenger". */
  messaging_channels?: string[];
  /** Unique people who messaged from this ad, split by app. `messages` stays the total. */
  messages_by_channel?: { whatsapp: number; instagram: number; messenger: number };
  daily_budget: number | null;
  lifetime_budget: number | null;
  budget_level: "campaign" | "ad_set" | null;
  impressions: number;
  reach: number;
  /** Meta didn't return its de-duplicated reach, so `reach` is the daily figures added up. */
  reach_estimated?: boolean;
  frequency: number | null;
  inline_link_clicks: number;
  clicks_all: number;
  messages: number;
  meta_conversations: number;
  meta_conversations_started: number;
  meta_new_contacts: number;
  meta_conversations_replied: number;
  meta_blocks: number;
  cost_per_meta_conversation: number | null;
  cost_per_messaging_contact: number | null;
  cost_per_new_messaging_contact: number | null;
  conversation_rate: number | null;
  meta_conversation_rate: number | null;
  messaging_reply_rate: number | null;
  messaging_block_rate: number | null;
  meta_anril_contact_match_rate: number | null;
  attribution_gap: number;
  clicked_no_message: number;
  no_message_rate: number | null;
  hot: number;
  hot_rate: number | null;
  spend: number;
  cpc: number | null;
  cost_per_message: number | null;
  ctr: number | null;
  cpm: number | null;
  cost_per_hot: number | null;
  /** Of the people who first messaged in the dates: booked (or already paid), paid, lost. */
  booked: number;
  paid: number;
  lost: number;
  /** ₹ those payers paid in won orders, whenever they paid. */
  revenue: number;
  /** Earned for every ₹1 spent. */
  roas: number | null;
  cost_per_booking: number | null;
  /** The ad's ready-made first message in Meta, if it has one. */
  prefilled_greeting_text?: string | null;
}

/** One person behind a messaging ad's "Actually messaged" count. */
export interface AdPerson {
  lead_id: string;
  name: string | null;
  phone: string | null;
  segment: string | null;
  result: "none" | "booked" | "paid" | "lost";
  /** ₹ paid in won orders. */
  earned: number;
  booked_for: string | null;
  messaged_at: string | null;
}

export interface AdFilterTree {
  campaigns: { id: string; name: string }[];
  adsets: { id: string; name: string; campaign_id: string | null }[];
  creatives: {
    id: string;
    name: string;
    meta_ad_id: string | null;
    tracking_code: string | null;
    messaging_channels?: string[];
    adset_id: string | null;
    campaign_id: string | null;
  }[];
  account_id: string | null;
}

export interface AdTrackingCodeResponse {
  code: string;
  prefilled_message: string;
  ad_creative_id: string;
  creative_name: string;
  meta_ad_id: string;
}

export interface AdPerformanceParams {
  campaign_id?: string;
  adset_id?: string;
  ad_creative_id?: string;
  date_from?: string;
  date_to?: string;
  /** One of the DELIVERY_GROUPS keys in ad_performance.py: active, paused,
   * archived, deleted, removed, issues. Omit for all statuses. */
  delivery_status?: string;
}

export interface MetaField {
  key: string;
  label: string;
  group: string;
  format: "number" | "money" | "percent" | "decimal" | "text" | "date" | "image";
  breakdown_ok: boolean;
}

export interface MetaBreakdown {
  key: string;
  label: string;
}

// ── Meta Instant Forms (lead ads) ──────────────────────────────────────────

/** "ready": forms can be read. "needs_permission": Meta hasn't granted leads_retrieval /
 * pages_manage_ads to Anril yet, or the Page was connected before they were added. */
export type InstantFormsState = "no_page" | "needs_permission" | "needs_reconnect" | "error" | "ready";

export interface InstantFormsStatus {
  state: InstantFormsState;
  page_id: string | null;
  /** Meta sends new leads to Anril the moment they're submitted. */
  subscribed: boolean;
  message: string | null;
  forms: number;
}

export interface InstantFormStats {
  leads: number;
  with_phone: number;
  template_sent: number;
  template_failed: number;
  /** Wrote back on WhatsApp after the template. */
  replied: number;
  from_ads: number;
  /** Live from Meta for the ads that brought these leads; null when Meta can't say. */
  spend: number | null;
  cost_per_lead: number | null;
}

export interface InstantFormSummary extends InstantFormStats {
  form_id: string;
  name: string;
  status: string | null;
  created_at: string | null;
  questions: number;
  /** Ads that use this form, running ones first. */
  ad_names?: string[];
  /** For a form no ad uses now: the ads its leads came from, newest first. */
  past_ad_names?: string[];
  template_id: string | null;
  template_name: string | null;
  /** The ready-made hello is allowed for this form (the per-form switch). */
  auto_hello?: boolean;
  /** New leads of this form get the ready-made hello right now (no template chosen, hello on and approved). */
  uses_hello?: boolean;
  last_lead_at: string | null;
}

/** none = not set up, waiting = Meta is checking it, approved, rejected = Meta said no (send again). */
export type InstantFormHelloStatus = "none" | "waiting" | "approved" | "rejected";

export interface InstantFormHello {
  status: InstantFormHelloStatus;
  name: string;
}

export interface InstantFormsOverview {
  date_from: string;
  date_to: string;
  spend_available: boolean;
  hello_template?: InstantFormHello;
  totals: InstantFormStats;
  forms: InstantFormSummary[];
}

export interface InstantFormQuestion {
  key: string;
  label: string | null;
  type: string | null;
}

export type InstantFormVariable =
  | { source: "field"; field: string }
  | { source: "text"; text: string };

export interface InstantFormDetail {
  form_id: string;
  name: string;
  status: string | null;
  locale: string | null;
  created_at: string | null;
  synced_at: string | null;
  questions: InstantFormQuestion[];
  template_id: string | null;
  template_variables: InstantFormVariable[];
  /** Who gets the template: everyone who fills the form, or only those who agreed to WhatsApp. */
  template_audience: InstantFormAudience;
  auto_hello?: boolean;
  hello_template?: InstantFormHello;
  date_from: string;
  date_to: string;
  spend_available: boolean;
  stats: InstantFormStats;
}

export type InstantFormTemplateStatus =
  | "pending" | "sending" | "sent" | "failed" | "no_template" | "no_phone" | "skipped_old" | "no_consent";

export type InstantFormAudience = "everyone" | "consented";

export type InstantFormDelivery = "delivered" | "read" | "failed" | "no_whatsapp";

export interface InstantFormLead {
  id: string;
  leadgen_id: string;
  meta_created_at: string;
  name: string | null;
  phone: string | null;
  email: string | null;
  /** Meta's field_data: one entry per question, keyed by question key. */
  answers: { name: string; values: string[] }[];
  ad_id: string | null;
  ad_name: string | null;
  adset_name: string | null;
  campaign_name: string | null;
  platform: string | null;
  is_organic: boolean;
  /** The Anril lead it became; null for leads imported from before the connection. */
  lead_id: string | null;
  received_via: "webhook" | "catch_up" | "import";
  template_status: InstantFormTemplateStatus;
  template_error: string | null;
  template_sent_at: string | null;
  /** What WhatsApp said about the message we sent; null until a receipt arrives. */
  delivery_status?: InstantFormDelivery | null;
  /** When the person was put in Call IQ because they have no WhatsApp. */
  sent_to_calling_at?: string | null;
  /** Ticked the form's consent checkbox (or said yes to a WhatsApp question); null = the form doesn't ask. */
  whatsapp_consent: boolean | null;
  replied: boolean;
}

export interface InstantFormLeadsResponse {
  data: InstantFormLead[];
  total: number;
  page: number;
  limit: number;
}

export type WaFormLanguage = "en" | "ta" | "tanglish";
export type WaFormFieldType = "text" | "long_text" | "email" | "phone" | "number" | "date" | "dropdown" | "single" | "multi";

export interface WaFormField {
  key: string;
  type: WaFormFieldType;
  label: string;
  required: boolean;
  options: string[];
}

export interface WaFormVersionStatus {
  state: "none" | "publishing" | "published" | "failed" | "retired";
  error: string | null;
  live: boolean;
  published_at: string | null;
}

export type WaFormTiming = "instead" | "after";

/** When Anril sends the form by itself (backend whatsapp_form_reach.clean_triggers). */
export interface WaFormTriggers {
  ai: { enabled: boolean; when: string };
  ads: { enabled: boolean; ad_ids: string[]; timing: WaFormTiming };
  broadcasts: { enabled: boolean; templates: string[]; timing: WaFormTiming };
}

export interface WaFormStats {
  sent: number;
  submitted: number;
  /** Services form only: bookings paid. */
  paid: number | null;
}

/** "order" and "booking" are live forms: they read the Catalogue / free times while the customer fills them. */
export type WaFormKind = "standard" | "order" | "booking";

export interface WaOrderSettings {
  /** How many different products one order can have (1-5). */
  max_items: number;
  ask_address: boolean;
}

export interface WaBookingSettings {
  days_ahead: number;
  slot_minutes: number;
  /** Customers per slot. */
  capacity: number;
  min_notice_minutes: number;
  /** mon..sun -> open ranges as ["HH:MM", "HH:MM"]; an empty list = closed. */
  hours: Record<string, [string, string][]>;
}

/** A live form's options (backend whatsapp_live_forms.clean_settings); {} for a standard form. */
export type WaFormSettings = Partial<WaOrderSettings> & Partial<WaBookingSettings>;

export interface WaFormDesign {
  id: string;
  name: string;
  kind: WaFormKind;
  settings: WaFormSettings;
  language: WaFormLanguage;
  fields: WaFormField[];
  /** Only the texts the client edited; the rest come from the language's starting texts. */
  texts: Record<string, string>;
  created_at: string;
  updated_at: string;
  status: WaFormVersionStatus;
  responses: number;
  /** What WhatsApp can't show yet, in plain words (empty = ready to publish). */
  problems: string[];
  /** A published version shows exactly this saved design. */
  live: boolean;
  triggers: WaFormTriggers;
  stats: WaFormStats;
}

export interface WaFormSetup {
  languages: { key: WaFormLanguage; name: string }[];
  /** Starting texts per language, keyed by text key. */
  texts: Record<WaFormLanguage, Record<string, string>>;
  text_limits: Record<string, number>;
  field_types: WaFormFieldType[];
  label_limits: Record<WaFormFieldType, number>;
  option_limit: number;
  max_options: Partial<Record<WaFormFieldType, number>>;
  max_fields: number;
  starters: { key: string; names: Record<WaFormLanguage, string> }[];
  live_kinds: { key: "order" | "booking"; names: Record<WaFormLanguage, string>; settings: WaFormSettings }[];
}

export interface WaFormList {
  services_form: { collect_with: "chat" | "form"; selling_on: boolean; status: WaFormVersionStatus; responses: number; stats: WaFormStats };
  forms: WaFormDesign[];
}

export interface WaFormResponseRow {
  id: string;
  lead_id: string | null;
  submitted_at: string;
  outcome: "received" | "link_sent" | "continued_in_chat" | "rejected" | "saved";
  name: string | null;
  phone: string | null;
  answers: Record<string, string>;
  offers: boolean;
}

export interface WaFormResponses {
  columns: string[];
  data: WaFormResponseRow[];
  total: number;
  page: number;
  limit: number;
}

export interface WaLeadFormAnswer {
  id: string;
  form_name: string;
  kind: "intake" | "custom";
  submitted_at: string;
  outcome: WaFormResponseRow["outcome"];
  answers: { label: string; value: string }[];
  offers: boolean;
}

export interface InstantFormTemplateOption {
  id: string;
  name: string;
  language: string;
  body_text: string;
  /** Number of {{n}} blanks in the body. */
  blanks: number;
  /** IMAGE / VIDEO / DOCUMENT header sent with the file saved on the template; null = no media. */
  header_media_type: "IMAGE" | "VIDEO" | "DOCUMENT" | "TEXT" | null;
  header_media_url: string | null;
  header_text: string | null;
}

export interface InstantFormRange {
  date_from?: string;
  date_to?: string;
}

export interface MetaFieldCatalog {
  fields: MetaField[];
  breakdowns: MetaBreakdown[];
}

export interface AllAdsRow {
  meta_ad_id: string;
  /** Meta's campaign / ad set ids: the Campaigns and Ad sets views group by them. */
  campaign_id?: string | null;
  adset_id?: string | null;
  ad_name: string;
  adset_name: string;
  campaign_name: string;
  destination_type: string | null;
  ad_type: string;
  breakdown: string | null;
  values: Record<string, unknown>;
}

export interface AllAdsResponse {
  data: AllAdsRow[];
  start_date: string | null;
  date_from: string;
  date_to: string;
}

export interface AllAdsParams {
  date_from?: string;
  date_to?: string;
  fields: string[];
  breakdown?: string;
  /** Skip the server's few-minute cache (Sync now). */
  refresh?: boolean;
}

export interface TrackedAd {
  ad_creative_id: string;
  creative_label: string;
  campaign_name: string;
  adset_name: string;
  delivery_status: string | null;
  destination_type: string | null;
  is_multi_destination: boolean;
  /** Chat apps this ad opens: "whatsapp", "instagram", "messenger". */
  messaging_channels?: string[];
  tracked: boolean;
}

export type AdBreakdownKey = "placement" | "age" | "gender" | "region" | "device";
export interface AdBreakdownValues {
  inline_link_clicks: number | null;
  spend: number | null;
  cost_per_inline_link_click: number | null;
  impressions: number | null;
  inline_link_click_ctr: number | null;
}
export interface AdBreakdownResponse {
  ad_creative_id: string;
  breakdown: AdBreakdownKey;
  date_from: string;
  date_to: string;
  start_date: string | null;
  overall: AdBreakdownValues | null;
  rows: { label: string; values: AdBreakdownValues }[];
}

export interface SyncStartInfo {
  start_date: string | null;
  connected_at: string | null;
  backfilled_from: string | null;
  earliest_ad_start: string | null;
  /** When the account last synced with Meta (ISO), for the "Last synced" note. */
  last_synced_at?: string | null;
  /** Meta said the token is expired (Graph code 190); goes away after the next good sync or a reconnect. */
  token_expired?: boolean;
  max_history_days: number;
  /** Only present on the response to PUT. */
  syncing?: boolean;
}

export { API_URL };

function instantFormsQuery(params: InstantFormRange & { search?: string; page?: number; limit?: number }): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== "") query.set(key, String(value));
  }
  const text = query.toString();
  return text ? `?${text}` : "";
}

// ---------------------------------------------------------------------------
// Anril Agents (companion characters). Backend: routes/companions.py, behind
// companions.manage. Example: a business's "Maya" support character.
// ---------------------------------------------------------------------------

export type CompanionMood = "calm" | "warm" | "happy" | "concerned" | "encouraging" | "serious";
export type CompanionStatus = "draft" | "live" | "paused";

export interface Companion {
  id: string;
  name: string;
  industry: "astrology" | "general";
  role: string;
  backstory: string;
  speaking_style: string;
  sample_lines: string[];
  goals: string[];
  temperament: string;
  default_mood: CompanionMood;
  language: string;
  /**
   * The AI model every reply from this character uses, e.g. "google/gemini-3.1-flash-lite".
   * The label to show comes from companionsApi.models().
   */
  model: string;
  /** Cheaper model for greetings and chit-chat (no file needed), e.g. "google/gemini-3.5-flash-lite". Missing or null = model. */
  small_talk_model?: string | null;
  rules: string[];
  knowledge_tag_id: string | null;
  /** The collection of books this character reads (Anril Agents knowledge base). */
  knowledge_collection_id?: string | null;
  /** Send the main resource whole (up to 40,000 characters) with every real question. Missing = off. */
  full_main_resource?: boolean;
  /** Think in a hidden working block before replying; visitors never see it, the Playground does. Missing = off. */
  working_step?: boolean;
  chart_guard?: boolean;   // astrology: no birth details to the model, replies checked against the chart
  /** Customer card: remembers what the chat says of the person's life (married, children, work, city). Missing = off; chart_guard characters always have it. */
  fact_card?: boolean;
  /** Knowledge tab Mixed (true): when no file covers the question, the character answers anyway and says it is its own reading. Strict (false): that answer is replaced by handoff_line. */
  own_reasoning?: boolean;
  /** What a Strict character says instead of an answer from no file, e.g. "இதற்கு நம் ஜோதிடரிடம் கேட்பது நல்லது.". Null = the generic line in its language. */
  handoff_line?: string | null;
  memory_level: 1 | 2;
  memory_engine: "card";
  history_messages: number;
  privacy_mode: "A" | "B";
  status: CompanionStatus;
  /** Set when the owner archived it (Archived tab). Null = active. */
  archived_at?: string | null;
  created_at?: string;
  updated_at?: string;
}

export type CompanionInput = Partial<Omit<Companion, "id" | "created_at" | "updated_at" | "archived_at">>;

/** A new agent. The three picks are only for a business on the new memory system, which the server refuses
 *  without them (422, `detail.code`). */
export type CompanionCreateInput = CompanionInput & {
  name: string;
  memory_engine_id?: string;
  reply_model_id?: string;
  memory_writer_model_id?: string;
};

export interface CompanionApiKey {
  id: string;
  key_prefix: string;
  status: "active" | "revoked";
  created_at: string;
  revoked_at: string | null;
  last_used_at: string | null;
}

export interface CompanionInstall {
  companion_id: string;
  status: CompanionStatus;
  widget_script_url: string;
  api_base: string;
  has_active_key: boolean;
  /** html/python/node: the website widget and its signing code. curl/chat_*: the server-to-server /chat call. */
  snippets: {
    html: string; python: string; node: string; curl: string;
    chat_python: string; chat_node: string; chat_php: string;
  };
}

/** A tool the business's own app runs, e.g. a business's get_account. Sent with each message, never stored. */
export interface CompanionAppTool {
  name: string;
  description: string;
  parameters?: Record<string, unknown>;
}

export interface CompanionToolCall {
  id: string;
  name: string;
  args?: Record<string, unknown>;
}

export interface CompanionReply {
  status: "done" | "tool_call";
  text: string | null;
  mood: string | null;
  turn_id: string | null;
  tool_calls: CompanionToolCall[];
  conversation_id: string | null;
  message_id: string | null;
  /** The model that answered (test chat only). */
  model?: string | null;
  /** Where the answer came from. Missing is the same as null. */
  basis?: "primary" | "book" | "own" | "chat" | null;
  /** The passages the answer relied on. Missing is the same as []. */
  sources?: { document: string; page_from: number; page_to: number }[];
  /** What was searched for this reply, one plain line per step (test chat only). Example: "Memory card: 6 lines". */
  trace?: string[];
  /** The hidden working the reply wrote first, cut from what visitors see (test chat only; working_step on). */
  working?: string | null;
  /** Where this test customer's memory stands after the reply (test chat only). */
  memory?: CompanionMemoryStatus;
  /** Why the reply failed, in plain words, when the AI call failed (test chat only; visitors see only the sorry line). */
  problem?: string | null;
  /** What the reply drew on about the person (test chat only). Example: { memory_hits: 2, card_lines: 6 }. */
  used?: { memory_hits: number; card_lines: number; kind?: "memories" };
  /** Only when reply_format was sent (an app, or the Playground's App view); null otherwise. */
  bubbles?: string[] | null;
  chips?: string[] | null;
  button?: string | null;
  tag?: string | null;
}

/** What an app sends on /chat to get bubbles, chips, a button and a tag. Example: {buttons: [{id: "astrologer", ...}], questions_left: 3}. */
export interface CompanionReplyFormat {
  buttons: { id: string; when: string; handoff?: boolean }[];
  questions_left?: number;
}

/** One saved line of a test customer's chat with a character, oldest first. Old replies carry no trace, time or model. */
export interface TestChatMessage {
  role: "user" | "assistant";
  text: string;
  mood: string | null;
  basis: "primary" | "book" | "own" | "chat" | null;
  sources: { document: string; page_from: number; page_to: number }[];
  at: string;
}

/**
 * How close a test customer is to the next memory save. Example: Level 2, 3 unread of 8 ->
 * { level: 2, unread: 3, saves_at: 8 }. Level 1 characters keep recent chat only.
 */
export interface CompanionMemoryStatus {
  level: 1 | 2;
  unread: number;
  saves_at: number;
}

/**
 * A made-up customer the owner chats as in the Playground. "You" is always first.
 * Example: { external_user_id: "owner-test:u1:t4k9xz", name: "Asha", is_you: false }.
 */
export interface TestPerson {
  external_user_id: string;
  name: string;
  is_you: boolean;
  /** Whose profile this person's sample app data is, e.g. Vivek testing Karthik's chart -> "Karthik". */
  profile_name?: string | null;
}

/** What "Save now" did. saved = facts written; nothing_new = no unread messages; busy = a save was already running; waiting = the last reply is still being written. */
export type SaveMemoryOutcome = "saved" | "nothing_new" | "busy" | "waiting";

export interface CompanionMemoryFact {
  id: string;
  section: "profile" | "people" | "life" | "preferences" | "threads";
  text: string;
  valid_from: string | null;
  valid_to: string | null;
  status: "active" | "closed";
  learned_by: string;
  categories?: string[];
  partially_outdated?: boolean;
  outdated_at?: string | null;
  invented_dates?: string[];
}

export type CompanionMemoryScope = "character" | "business";

/** The Diary tab: the "earlier today" note and one line per past day (newest first). */
export interface CompanionDiary {
  today: { day: string | null; text: string } | null;
  days: { day: string; text: string }[];
}

export interface CompanionOverview {
  characters: number;
  live_characters: number;
  /** Real people, not Playground test chats or forgotten people. */
  people: number;
  messages_this_week: number;
  active_keys: number;
  key_last_used_at: string | null;
  model: string | null;
  /** Model and its provider's API key are both set, so characters can answer. */
  model_ready: boolean;
}

export interface CompanionPerson {
  external_user_id: string;
  /** For a Playground test customer: the name the owner typed; null for "You". */
  display_name: string | null;
  /** A Playground test customer (the Memories page tags it "Playground"). */
  is_test: boolean;
  /** null when the character is in privacy mode B, or when its memory engine can't be reached. */
  fact_count: number | null;
  /** True when the count is null only because the new memory engine is down (not privacy). */
  fact_count_unavailable?: boolean;
  message_count: number;
  last_seen_at: string;
}

/** An error from the API with its HTTP status (409 duplicate name, 422 bad field, ...). */
export type ApiError = Error & { status?: number; detail?: unknown };

export type CompanionModel = { id: string; label: string };

/** Where a Playground search or chat looks. */
export type PlaygroundSources = "all" | "memories" | "knowledge";

/**
 * The Playground's search and memory settings, sent with test chats and searches.
 * A field left out means "what live chat does". Example: { memory_floor: 0.6, rerank: false }.
 */
export type PlaygroundSettings = {
  sources?: PlaygroundSources;
  /** 1 to 20 */
  results?: number;
  /** 0 to 1: lowest meaning score a memory needs to be kept. */
  memory_floor?: number;
  /** 0 to 3: lowest judge mark a knowledge passage needs to be kept. */
  judge_min?: number;
  rerank?: boolean;
  rewrite?: boolean;
  memory_card?: boolean;
  mode?: "auto" | "agentic";
};

/** What live chat uses today, so the panel can say "Live chat uses 0.70". */
export type PlaygroundDefaults = Required<PlaygroundSettings>;

export type CompanionRequestKind = "chat" | "chat_continue" | "widget_session" | "widget_chat" | "widget_continue";
export type RequestStage =
  | "agent_lookup"
  | "slot_wait"
  | "setup"
  | "embedding"
  | "memory_retrieval"
  | "knowledge_retrieval"
  | "prompt_build"
  | "reply_generation"
  | "reply_finalize"
  | "save_exchange"
  | "memory_write"
  | "extraction";
export type RequestDiagnostics = {
  version: 1;
  outcome: "done" | "tool_call" | "error" | "ok";
  failure_code?: string;
  failed_stages?: string[];
  stages_ms: Partial<Record<RequestStage, number>>;
  memory?: { retrieved_count?: number; supplied_count?: number; supplied?: boolean; write_status?: "buffered" | "dispatched" | "skipped" | "blocked" | "failed" };
  usage?: { calls: number; calls_with_usage: number; input_tokens?: number; output_tokens?: number; embedding_tokens?: number };
};
export type CompanionRequestRow = {
  diagnostics?: RequestDiagnostics | null;
  id: number;
  companion_id: string | null;
  companion_name: string | null;
  kind: CompanionRequestKind;
  external_user_id: string | null;
  status: number;
  ms: number;
  created_at: string;
};
export type RequestDiagnosticsSummary = {
  measured_requests: number;
  stage_latency: Partial<Record<RequestStage, { count: number; mean_ms: number; median_ms: number | null; p95_ms: number | null }>>;
  failure_codes: Record<string, number>;
  failed_stages: Record<string, number>;
  by_companion: Record<string, { requests: number; errors: number; success_rate: number | null; measured: number; median_ms: number | null; p95_ms: number | null }>;
  tokens: { calls: number; calls_with_usage: number; input_tokens: number | null; output_tokens: number | null; embedding_tokens: number | null };
};
export type CompanionRequestLog = {
  requests: CompanionRequestRow[];
  daily: { date: string; ok: number; error: number }[];
  total: number;
  errors: number;
  median_ms: number | null;
  p95_ms?: number | null;
  offset?: number;
  limit?: number;
  has_more?: boolean;
  capped: boolean;
  diagnostics_summary?: RequestDiagnosticsSummary;
};
export type AgentAnalytics = {
  source: "connected_api";
  window: { days: number; from_date: string | null; to_date: string | null };
  total: number;
  errors: number;
  success_rate: number | null;
  median_ms: number | null;
  p95_ms: number | null;
  capped: boolean;
  daily: { date: string; ok: number; error: number }[];
  measured_requests: number;
  stage_latency: RequestDiagnosticsSummary["stage_latency"];
  failure_codes: Record<string, number>;
  failed_stages: Record<string, number>;
  tokens: RequestDiagnosticsSummary["tokens"];
  by_agent: {
    companion_id: string | null;
    name: string;
    requests: number;
    errors: number;
    success_rate: number | null;
    measured: number;
    median_ms: number | null;
    p95_ms: number | null;
  }[];
  provider_costs_included: boolean;
  pricing_note: string;
};

/** Agents -> Usage: this cycle's agent replies against the plan (GET /companions/usage). */
export type AgentUsage = {
  period_start: string;
  period_end: string | null;
  used: number;
  included: number;
  over: number;
  plan: { included: number; monthly_price: number } | null;
  daily: { date: string; count: number; by_companion: Record<string, number> }[];
  companions: Record<string, string>;
  capped: boolean;
};

export type CompanionSearchIn = PlaygroundSources;
export type CompanionKnowledgeHit = {
  document: string;
  page_from: number;
  page_to: number;
  heading_path: string;
  text: string;
  /** 1 = the main resource, 2 = another book. */
  tier: number;
  step: "main" | "shortcut" | "books";
  /** The judge's mark 0 to 3. null = the judge was off. */
  score: number | null;
  /** Meaning match 0 to 1. null = not measured. */
  meaning: number | null;
  /** false = the judge (or the cut-off) dropped it. */
  kept: boolean;
};
export type CompanionMemoryHit = {
  kind: "messages" | "diary" | "fact";
  day: string | null;
  text: string;
  meaning: number | null;
  /** Word-match score, used when no person was given. */
  words: number | null;
  /** false = below the strictness floor. */
  kept: boolean;
  section?: string;
  /** Words mode (no person given) still says whose fact it is, and whether it is closed. */
  external_user_id?: string;
  display_name?: string | null;
  status?: "active" | "closed";
};
export type CompanionSearchResult = {
  in: CompanionSearchIn;
  /** false = small talk, nothing was searched. */
  needs_docs: boolean;
  /** true = the character has no collection to read. */
  no_collection: boolean;
  rewritten: { english: string; tamil: string; terms: string[]; needs_docs: boolean } | null;
  /** Kept first. */
  knowledge: CompanionKnowledgeHit[];
  /** Kept first, then below-floor. */
  memories: CompanionMemoryHit[];
  /** "words" = no person given: plain word match on facts across everyone. */
  memory_mode: "meaning" | "words" | null;
  memories_hidden: "private" | null;
  /** true = the knowledge side failed during an "all" search; memories still came back. */
  knowledge_error?: boolean;
};

const COMPANIONS = "/api/v1/companions";

export const companionsApi = {
  /** Active characters. archived=true → the Archived tab. */
  list: (archived = false) =>
    apiFetch<{ companions: Companion[] }>(archived ? `${COMPANIONS}?archived=true` : COMPANIONS).then((r) => r.companions),
  /** Hide it and stop it answering (status becomes paused). Chats and memory are kept. */
  archive: (id: string) => apiFetch<Companion>(`${COMPANIONS}/${id}/archive`, { method: "POST" }),
  /** Back to the list as Draft. */
  restore: (id: string) => apiFetch<Companion>(`${COMPANIONS}/${id}/restore`, { method: "POST" }),
  /** Delete permanently, with its chats and memory. Cannot be undone. */
  remove: (id: string) => apiFetch<void>(`${COMPANIONS}/${id}`, { method: "DELETE" }),
  get: (id: string) => apiFetch<Companion>(`${COMPANIONS}/${id}`),
  create: (data: CompanionCreateInput) =>
    apiFetch<Companion>(COMPANIONS, { method: "POST", body: JSON.stringify(data) }),
  update: (id: string, changes: CompanionInput) =>
    apiFetch<Companion>(`${COMPANIONS}/${id}`, { method: "PATCH", body: JSON.stringify(changes) }),

  overview: () => apiFetch<CompanionOverview>(`${COMPANIONS}/overview`),

  memorySettings: () => apiFetch<{ memory_scope: CompanionMemoryScope }>(`${COMPANIONS}/memory-settings`),
  setMemorySettings: (memory_scope: CompanionMemoryScope) =>
    apiFetch<{ memory_scope: CompanionMemoryScope }>(`${COMPANIONS}/memory-settings`, {
      method: "PUT",
      body: JSON.stringify({ memory_scope }),
    }),

  keys: () => apiFetch<{ keys: CompanionApiKey[]; max_active: number }>(`${COMPANIONS}/keys`),
  createKey: () => apiFetch<CompanionApiKey & { key: string }>(`${COMPANIONS}/keys`, { method: "POST" }),
  revokeKey: (id: string) => apiFetchNoContent(`${COMPANIONS}/keys/${id}`, { method: "DELETE" }),

  install: (id: string) => apiFetch<CompanionInstall>(`${COMPANIONS}/${id}/install`),

  testChat: (
    id: string,
    message: string,
    opts: {
      tools?: CompanionAppTool[];
      model?: string;
      use_memory?: boolean;
      settings?: PlaygroundSettings;
      /** A test customer's external_user_id; left out = "You". */
      test_person?: string;
      /** "Try again": the server deletes the newest question + answer, then answers the same message again. */
      retry?: boolean;
      /** App view: the reply comes back as the client's app gets it. */
      reply_format?: CompanionReplyFormat;
      /** The language an app would send on /chat for this message, e.g. "Tanglish"; left out = the character's. */
      reply_language?: string;
    } = {},
  ) =>
    apiFetch<CompanionReply>(`${COMPANIONS}/${id}/test-chat`, {
      method: "POST",
      body: JSON.stringify({ message, ...opts }),
    }, PLAYGROUND_REPLY_TIMEOUT_MS),
  continueTestChat: (turn_id: string, results: { id: string; output: unknown }[]) =>
    apiFetch<CompanionReply>(`${COMPANIONS}/test-chat/continue`, {
      method: "POST",
      body: JSON.stringify({ turn_id, results }),
    }, PLAYGROUND_REPLY_TIMEOUT_MS),

  personMemory: (id: string, externalUserId: string) =>
    apiFetch<{ facts: CompanionMemoryFact[]; memory_scope: CompanionMemoryScope; engine?: string }>(
      `${COMPANIONS}/${id}/people/${encodeURIComponent(externalUserId)}/memory`,
    ),
  correctFact: (id: string, externalUserId: string, factId: string, expectedText: string, text: string) =>
    apiFetch<{ text: string }>(`${COMPANIONS}/${id}/people/${encodeURIComponent(externalUserId)}/memory/${factId}`, {
      method: "PATCH",
      body: JSON.stringify({ expected_text: expectedText, text }),
    }),
  factHistory: (id: string, externalUserId: string, factId: string, includeDetails = true) =>
    apiFetch<{
      changes: {
        at: string | null;
        event: string;
        old_memory?: string | null;
        new_memory?: string | null;
        actor_id?: string | null;
        role?: string | null;
      }[];
    }>(
      `${COMPANIONS}/${id}/people/${encodeURIComponent(externalUserId)}/memory/${factId}/history${includeDetails ? "?include_details=true" : ""}`,
    ),
  personDiary: (id: string, externalUserId: string) =>
    apiFetch<CompanionDiary>(`${COMPANIONS}/${id}/people/${encodeURIComponent(externalUserId)}/diary`),
  deleteDiaryDay: (id: string, externalUserId: string, day: string) =>
    apiFetchNoContent(`${COMPANIONS}/${id}/people/${encodeURIComponent(externalUserId)}/diary/${day}`, {
      method: "DELETE",
    }),
  deleteRecap: (id: string, externalUserId: string) =>
    apiFetchNoContent(`${COMPANIONS}/${id}/people/${encodeURIComponent(externalUserId)}/recap`, { method: "DELETE" }),
  requests: (params: {
    kind?: CompanionRequestKind | "";
    status?: "ok" | "error" | "";
    days?: number;
    offset?: number;
    limit?: number;
    companion_id?: string;
  } = {}) => {
    const query = new URLSearchParams();
    if (params.kind) query.set("kind", params.kind);
    if (params.status) query.set("status", params.status);
    if (params.days) query.set("days", String(params.days));
    if (params.offset) query.set("offset", String(params.offset));
    if (params.limit) query.set("limit", String(params.limit));
    if (params.companion_id) query.set("companion_id", params.companion_id);
    const qs = query.toString();
    return apiFetch<CompanionRequestLog>(`${COMPANIONS}/requests${qs ? `?${qs}` : ""}`);
  },
  requestFeedback: (ids: number[]) =>
    apiFetch<{ feedback: Record<string, { category: string; updated_at: string | null }>; storage_pending: boolean }>(
      `${COMPANIONS}/requests/feedback?ids=${encodeURIComponent(ids.join(","))}`,
    ),
  saveRequestFeedback: (requestId: number, category: string) =>
    apiFetch<{ persisted: boolean; storage_pending: boolean; category: string; updated_at: string | null }>(
      `${COMPANIONS}/requests/${requestId}/feedback`,
      { method: "PUT", body: JSON.stringify({ category }) },
    ),
  requestDetail: (requestId: number) =>
    apiFetch<CompanionRequestRow & { feedback?: { category: string; updated_at: string | null } | null; feedback_storage_pending?: boolean }>(
      `${COMPANIONS}/requests/${requestId}`,
    ),
  analytics: (params: { days?: number; from_date?: string; to_date?: string; companion_id?: string } = {}) => {
    const query = new URLSearchParams();
    if (params.days) query.set("days", String(params.days));
    if (params.from_date) query.set("from_date", params.from_date);
    if (params.to_date) query.set("to_date", params.to_date);
    if (params.companion_id) query.set("companion_id", params.companion_id);
    const qs = query.toString();
    return apiFetch<AgentAnalytics>(`${COMPANIONS}/analytics${qs ? `?${qs}` : ""}`);
  },

  usage: () => apiFetch<AgentUsage>(`${COMPANIONS}/usage`),

  models: () =>
    apiFetch<{ models: CompanionModel[]; default: string | null; playground_defaults?: PlaygroundDefaults }>(`${COMPANIONS}/models`),

  search: (
    id: string,
    body: { in: CompanionSearchIn; q: string; limit?: number; external_user_id?: string; settings?: PlaygroundSettings },
  ) =>
    apiFetch<CompanionSearchResult>(`${COMPANIONS}/${id}/search`, { method: "POST", body: JSON.stringify(body) }),

  people: (id: string, params: { q?: string; limit?: number; offset?: number } = {}) => {
    const query = new URLSearchParams();
    if (params.q) query.set("q", params.q);
    if (params.limit) query.set("limit", String(params.limit));
    if (params.offset) query.set("offset", String(params.offset));
    const qs = query.toString();
    return apiFetch<{ people: CompanionPerson[]; total: number; privacy_mode: "A" | "B" }>(
      `${COMPANIONS}/${id}/people${qs ? `?${qs}` : ""}`,
    );
  },
  /** The owner's test customers for the Playground ("You" first) and how many they may have. */
  testPeople: () => apiFetch<{ people: TestPerson[]; max: number }>(`${COMPANIONS}/test-people`),
  /** Add a test customer. 409 when the max is reached. */
  createTestPerson: (name: string) =>
    apiFetch<TestPerson>(`${COMPANIONS}/test-people`, { method: "POST", body: JSON.stringify({ name }) }),
  /** Wipe the test customer's chats and memories and remove it from the list. "You" cannot be deleted (400). */
  deleteTestPerson: (externalUserId: string) =>
    apiFetchNoContent(`${COMPANIONS}/test-people/${encodeURIComponent(externalUserId)}`, { method: "DELETE" }),
  /** Wipe the chats and memories but keep the name; the next chat is a first visit. Same id comes back. */
  startOverTestPerson: (externalUserId: string) =>
    apiFetch<TestPerson>(`${COMPANIONS}/test-people/${encodeURIComponent(externalUserId)}/start-over`, { method: "POST" }),
  /** The sample app data saved for a test person (e.g. Meena's chart) and whose profile it is; null when none. */
  testPersonAppData: (externalUserId: string) =>
    apiFetch<{ app_data: string | null; profile_name: string | null }>(
      `${COMPANIONS}/test-people/${encodeURIComponent(externalUserId)}/app-data`,
    ),
  /** Save a test person's sample app data and whose profile it is; every Playground message as them sends both. Blank clears. 422 over 12,000 characters. */
  saveTestPersonAppData: (externalUserId: string, appData: string, profileName: string) =>
    apiFetch<{ app_data: string | null; profile_name: string | null }>(
      `${COMPANIONS}/test-people/${encodeURIComponent(externalUserId)}/app-data`,
      { method: "PUT", body: JSON.stringify({ app_data: appData, profile_name: profileName }) },
    ),
  /** Memory status of one test customer with one character. */
  testPersonMemory: (id: string, externalUserId: string) =>
    apiFetch<CompanionMemoryStatus>(`${COMPANIONS}/${id}/test-people/${encodeURIComponent(externalUserId)}/memory`),
  /** The saved chat of one test customer with one character: newest 50, oldest first. */
  testPersonChat: (id: string, externalUserId: string) =>
    apiFetch<{ messages: TestChatMessage[] }>(`${COMPANIONS}/${id}/test-people/${encodeURIComponent(externalUserId)}/chat`),
  /** "Save now": run the memory save early. facts is null in privacy mode B. 409 for a Level 1 character, 502 if the AI call failed. */
  saveTestPersonMemory: (id: string, externalUserId: string) =>
    apiFetch<{ outcome: SaveMemoryOutcome; facts: number | null }>(
      `${COMPANIONS}/${id}/test-people/${encodeURIComponent(externalUserId)}/save-memory`,
      { method: "POST" },
    ),
  /** "Delete this person": chats and facts with every character. */
  forgetPerson: (externalUserId: string) =>
    apiFetchNoContent(`${COMPANIONS}/people/${encodeURIComponent(externalUserId)}`, { method: "DELETE" }),
  deleteFact: (id: string, externalUserId: string, factId: string) =>
    apiFetchNoContent(`${COMPANIONS}/${id}/people/${encodeURIComponent(externalUserId)}/memory/${factId}`, {
      method: "DELETE",
    }),
};

// ---------------------------------------------------------------------------
// Anril Agents knowledge base: collections of files, read page by page.
// Backend: routes/companion_kb.py. Example: a "Product guides"
// collection holds "Returns policy.pdf", 32 pages, read by Maya.
// ---------------------------------------------------------------------------

export type KbCollection = {
  id: string;
  name: string;
  book_count: number;
  page_count: number;
  pages_ok: number;
  read_by: { id: string; name: string }[];
  created_at: string;
  updated_at: string;
};
export type KbDocStatus = "processing" | "ready" | "ready_with_gaps" | "failed";
export type KbDocument = {
  id: string;
  collection_id: string;
  collection_name: string;
  title: string;
  file_type: string;
  size_bytes: number;
  tier: 1 | 2;
  page_count: number;
  status: KbDocStatus;
  source: "upload" | "sales_copy" | "owner_answers" | "web";
  error: string | null;
  pages_ok: number;
  pages_failed: number;
  pages_pending: number;
  failed_pages: number[];
  created_at: string;
  updated_at: string;
};
export type KbPage = {
  page_no: number;
  status: "pending" | "ok" | "failed";
  method: "text_layer" | "ocr" | null;
  attempts: number;
  char_count: number;
  error: string | null;
  updated_at: string;
  /** Only on getPage, not on listPages. */
  text?: string | null;
};
export type KbPassage = {
  id: string;
  seq: number;
  heading_path: string;
  text: string;
  page_from: number;
  page_to: number;
  tier: 1 | 2;
};
export type KbLimits = { max_bytes: number; accepted_types: string[] };
export type KbUploadTicket = { draft_id: string; upload_url: string; token: string; path: string; file_type: string };
export type KbSalesDocument = { id: string; name: string; file_type: string; created_at: string };
export type KbShortcut = {
  id: string;
  topic: string;
  document_id: string;
  document_title: string;
  pages: { page_from: number; page_to: number }[];
  uses: number;
  companion_id: string;
  companion_name: string;
  created_at: string;
};
export type KbGap = {
  id: string;
  topic: string;
  ask_count: number;
  last_asked_at: string;
  companion_id: string;
  companion_name: string;
};

const COMPANION_KB = "/api/v1/companion-kb";

/**
 * POST a JSON body to a route that answers with no result we read (204 or a small ack).
 * apiFetchNoContent drops the JSON content type, so a body-carrying POST needs this.
 * Same auth and same errors as apiFetch.
 */
async function kbPostJsonNoResult(path: string, body: unknown): Promise<void> {
  const authHeaders = await getAuthHeaders();
  const res = await fetch(`${API_URL}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...authHeaders },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    if (res.status === 401 && typeof window !== "undefined") window.location.href = "/login";
    const err = await res.json().catch(() => ({ detail: "Request failed" }));
    const error = new Error(errorDetailText(err.detail, "Request failed")) as ApiError;
    error.status = res.status;
    throw error;
  }
}

export const companionKbApi = {
  listCollections: () => apiFetch<KbCollection[]>(`${COMPANION_KB}/collections`),
  /** 409 = the name is taken. */
  createCollection: (name: string) =>
    apiFetch<KbCollection>(`${COMPANION_KB}/collections`, { method: "POST", body: JSON.stringify({ name }) }),
  renameCollection: (id: string, name: string) =>
    apiFetch<KbCollection>(`${COMPANION_KB}/collections/${id}`, { method: "PATCH", body: JSON.stringify({ name }) }),
  /** 409 = the collection still has books; the error text is meant for the owner. */
  deleteCollection: (id: string) => apiFetchNoContent(`${COMPANION_KB}/collections/${id}`, { method: "DELETE" }),

  limits: () => apiFetch<KbLimits>(`${COMPANION_KB}/limits`),

  listDocuments: (opts: { collectionId?: string; limit?: number } = {}) => {
    const query = new URLSearchParams();
    if (opts.collectionId) query.set("collection_id", opts.collectionId);
    if (opts.limit) query.set("limit", String(opts.limit));
    const qs = query.toString();
    return apiFetch<KbDocument[]>(`${COMPANION_KB}/documents${qs ? `?${qs}` : ""}`);
  },
  getDocument: (id: string) => apiFetch<KbDocument>(`${COMPANION_KB}/documents/${id}`),
  /** Per-page status, no text. */
  listPages: (id: string) => apiFetch<KbPage[]>(`${COMPANION_KB}/documents/${id}/pages`),
  /** One page, with its text. */
  getPage: (id: string, pageNo: number) => apiFetch<KbPage>(`${COMPANION_KB}/documents/${id}/pages/${pageNo}`),
  listPassages: (id: string) => apiFetch<KbPassage[]>(`${COMPANION_KB}/documents/${id}/passages`),

  /** Step 1 of an upload: get a ticket, then uploadToTicket(), then registerDocument(). */
  createUpload: (name: string, sizeBytes: number) =>
    apiFetch<KbUploadTicket>(`${COMPANION_KB}/uploads`, {
      method: "POST",
      body: JSON.stringify({ name, size_bytes: sizeBytes }),
    }),
  registerDocument: (body: { draft_id: string; collection_id: string; tier: 1 | 2; title?: string }) =>
    apiFetch<KbDocument>(`${COMPANION_KB}/documents`, { method: "POST", body: JSON.stringify(body) }),
  updateDocument: (id: string, body: { tier?: 1 | 2; title?: string }) =>
    apiFetch<KbDocument>(`${COMPANION_KB}/documents/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteDocument: (id: string) => apiFetchNoContent(`${COMPANION_KB}/documents/${id}`, { method: "DELETE" }),
  retryDocument: (id: string) =>
    apiFetch<{ requeued: number }>(`${COMPANION_KB}/documents/${id}/retry`, { method: "POST" }),

  listSalesDocuments: () => apiFetch<KbSalesDocument[]>(`${COMPANION_KB}/sales-documents`),
  addFromSales: (body: { sales_document_id: string; collection_id: string; tier: 1 | 2 }) =>
    apiFetch<KbDocument>(`${COMPANION_KB}/documents/from-sales`, { method: "POST", body: JSON.stringify(body) }),
  /** Reads one public web page and adds its text to the collection as a file. */
  addFromWeb: (body: { url: string; collection_id: string; tier: 1 | 2 }) =>
    apiFetch<KbDocument>(`${COMPANION_KB}/documents/from-web`, { method: "POST", body: JSON.stringify(body) }),

  listShortcuts: (collectionId: string) =>
    apiFetch<KbShortcut[]>(`${COMPANION_KB}/collections/${collectionId}/shortcuts`),
  deleteShortcut: (id: string) => apiFetchNoContent(`${COMPANION_KB}/shortcuts/${id}`, { method: "DELETE" }),

  listGaps: (collectionId: string) => apiFetch<KbGap[]>(`${COMPANION_KB}/collections/${collectionId}/gaps`),
  answerGap: (id: string, answer: string) => kbPostJsonNoResult(`${COMPANION_KB}/gaps/${id}/answer`, { answer }),
  dismissGap: (id: string) => apiFetchNoContent(`${COMPANION_KB}/gaps/${id}/dismiss`, { method: "POST" }),

  /**
   * Sends the file straight to storage (a signed upload URL), not through the
   * backend. The URL carries the permission, so no Authorization header.
   * XMLHttpRequest, not fetch, so progress can be reported.
   * Aborting `signal` stops the upload and rejects with UploadCancelledError.
   */
  uploadToTicket: (ticket: KbUploadTicket, file: File, onProgress?: (fraction: number) => void, signal?: AbortSignal) =>
    new Promise<void>((resolve, reject) => {
      if (signal?.aborted) {
        reject(new UploadCancelledError());
        return;
      }
      const xhr = new XMLHttpRequest();
      signal?.addEventListener("abort", () => xhr.abort(), { once: true });
      xhr.open("PUT", ticket.upload_url);
      xhr.setRequestHeader("Content-Type", file.type || "application/octet-stream");
      xhr.upload.onprogress = (e) => {
        if (onProgress && e.lengthComputable && e.total > 0) onProgress(e.loaded / e.total);
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          onProgress?.(1);
          resolve();
        } else {
          reject(new Error(`Upload failed (${xhr.status}). Please try again.`));
        }
      };
      xhr.onerror = () => reject(new Error("Upload failed. Check your connection and try again."));
      xhr.ontimeout = () => reject(new Error("Upload timed out. Please try again."));
      xhr.onabort = () => reject(new UploadCancelledError());
      xhr.send(file);
    }),
};

/** The person pressed Cancel while a knowledge file was uploading. Not a failure: nothing was saved. */
export class UploadCancelledError extends Error {
  constructor() {
    super("Upload cancelled.");
    this.name = "UploadCancelledError";
  }
}

/** For 204 responses (no JSON body). Same errors as apiFetch. */
async function apiFetchNoContent(path: string, opts: RequestInit): Promise<void> {
  const authHeaders = await getAuthHeaders();
  const res = await fetch(`${API_URL}${path}`, { ...opts, headers: { ...authHeaders } });
  if (!res.ok) {
    if (res.status === 401 && typeof window !== "undefined") window.location.href = "/login";
    const err = await res.json().catch(() => ({ detail: "Request failed" }));
    const error = new Error(errorDetailText(err.detail, "Request failed")) as ApiError;
    error.status = res.status;
    throw error;
  }
}


// ── Commerce > Orders & payments ───────────────────────────────────────────────
/** A chat order waiting for Accept / Decline (backend services/shop_accept.py list_waiting). */
export interface OrderRequest {
  id: string;
  customer: string;
  lead_id: string;
  total_paise: number;
  /** "Pick up" or "Delivery to 14 Race Course Road, 641018" */
  how: string;
  items: number;
  accept_by: string;
  created_at: string | null;
}

export type OrderChip = "all" | "waiting" | "advance" | "paid" | "pack" | "quote" | "cancelled";
export type OrderPaymentState = "paid" | "advance" | "waiting" | "quote" | "cancelled";
export type OrderDeliveryState = "taken" | "none" | "working" | "ready" | "shipped" | "delivered";
/** v9.2 screen 127: "Remind all" counts (dry run) or results (sent). */
export type RemindAllResult = {
  ready: number; will_send: number; skipped_recent: number; skipped_cant: number;
  sent: number; share_only: number; failed: number; left: number;
};

export type OrderMessageKind = "bill" | "confirmed" | "ready" | "shipped" | "delivered" | "reminder" | "pay_link" | "quote" | "quote_reminder" | "refund" | "cancelled" | "stage";
export type RefundMethod = "razorpay" | "cash" | "upi" | "bank_transfer";

/** One named step between the order and Ready (Order settings). */
export interface OrderStage { name: string; tell_customer: boolean; /** the owner's own words; "" = the usual line */ message: string }
/** Where an order is: its own copy of the stage name, its place from 0, and the next stage while it is being worked on. */
export interface OrderWorkStage { name: string; position: number; total: number; next: string | null }
export interface OrderStageMove { from: string | null; to: string; by: string | null; at: string }

export interface OrderRow {
  id: string;
  label: string;
  created_at: string;
  channel: "online" | "store";
  customer: { lead_id: string | null; name: string | null; phone: string | null; wa_username?: string | null; wa_user_id?: string | null; came_from: string };
  items: string;
  total_paise: number;
  paid_paise: number;
  refunded_paise: number;
  balance_paise: number;
  payment: OrderPaymentState;
  payment_note: string;
  handover: "taken" | "pickup" | "courier" | null;
  delivery: OrderDeliveryState;
  /** null before work starts */
  work_stage: OrderWorkStage | null;
  courier: string | null;
  tracking_id: string | null;
  needs_packing: boolean;
  next_action: "remind" | "collect" | "tracking" | "ready" | "open";
  invoice_number: string | null;
}

export interface OrdersPage {
  data: OrderRow[];
  counts: Record<OrderChip, number>;
  cards: {
    money_in: { paise: number; orders: number; refunded_paise: number };
    to_collect: { paise: number; orders: number; reminders_on: number };
    to_pack: { orders: number; over_2_days: number };
    gst: { paise: number; bills: number };
  };
}

export interface OrderDetail extends OrderRow {
  stage: "quoted" | "awaiting_payment" | "won" | "lost";
  source: string;
  items_full: { id: string; name: string; variant_label: string | null; qty: number; unit_price_paise: number; gst_rate: number | null; line_total_paise: number }[];
  discount_paise: number;
  gst_paise: number;
  bill_type: "gst" | "simple";
  buyer_gstin: string | null;
  buyer_business: string | null;
  prices_include_gst: boolean;
  notes: string | null;
  ready_by: string | null;
  ready_at: string | null;
  shipped_at: string | null;
  delivered_at: string | null;
  won_at: string | null;
  lost_reason: string | null;
  payment_link: string | null;
  invoice_issued_at: string | null;
  bill_url: string | null;
  /** The picture (simple bill) or GST invoice PDF that WhatsApp carries on top of the bill message. */
  bill_file_url: string | null;
  sold_by: { name: string | null; ai: boolean };
  payments: { id: string; amount_paise: number; method: string; method_label: string; kind: string; paid_at: string; received_by_name: string | null; note: string | null }[];
  messages: { id: string; kind: OrderMessageKind; sent_via: "text" | "template" | "share"; body: string | null; created_at: string; ticks: string }[];
  upcoming: { kind: string; at: string | null; note: string }[];
  customer_full: { lead_id: string | null; name: string | null; phone: string | null; wa_username?: string | null; wa_user_id?: string | null; segment: string | null; came_from: string; order_count: number };
  reminders: { sent: number; from: string | null; last_at: string | null };
  refunds: { id: string; amount_paise: number; method: RefundMethod; method_label: string; reason: string | null; status: "done" | "pending" | "failed"; credit_note_number: string | null; created_at: string }[];
  refundable_paise: number;
  razorpay_refundable_paise: number;
  quote: { valid_until: string | null; sent_at: string | null; accepted_at: string | null; advance_paise: number; ready_in_days: number | null };
  /** What "Mark ready" will send, for the preview box; null once it can't be marked ready. */
  ready_preview: string | null;
  /** "Advance rule 30% (₹3,150). Staff changed it to ₹3,000 for this order." */
  advance_note: string | null;
  /** deal_item_id -> pieces that can still go back on the shelf (part refund by items). */
  returnable: Record<string, number>;
  settings: { working_label: string; stages: Omit<OrderStage, "message">[] };
  /** Each move between stages, oldest first. */
  stage_moves: OrderStageMove[];
  /** WhatsApp shop orders only (null for staff-made orders): how they pay and where it goes. */
  shop: OrderShop | null;
}

export interface OrderShop {
  payment: "online" | "cod";
  ship_to: { name: string | null; phone: string | null; line1: string | null; line2: string | null; city: string | null; state: string | null; pincode: string | null };
  /** COD: the customer must confirm by then or the order is cancelled; null once it can't be confirmed any more. */
  cod_confirm_by: string | null;
  cod_confirmed_at: string | null;
}

export interface OrderSettings {
  /** the first stage's name */
  working_label: string;
  /** 1 to 6, in order */
  stages: OrderStage[];
  google_review_link: string;
  /** The start of each new order number, e.g. "AST-" gives AST-0011. Old orders keep theirs. */
  order_number_prefix: string;
}

export interface DayClosing {
  day: string;
  money_in: { paise: number; bills: number; average_paise: number };
  methods: { method: string; label: string; paise: number; orders: number }[];
  refunds: { paise: number; items: { name: string; method: string; paise: number }[] };
  expenses: { paise: number; items: { id: string; label: string; amount_paise: number; spent_by: string | null; created_at: string }[] };
  drawer: {
    opening_paise: number; opening_from: "closing" | "yesterday" | "none";
    cash_sales_paise: number; cash_refunds_paise: number; cash_expenses_paise: number; expected_paise: number;
  };
  closed: { opening_paise: number; expected_paise: number; counted_paise: number; difference_paise: number; note: string | null; closed_at: string } | null;
  running_low: { name: string; left: number }[];
  /** Batches & expiry: expired and ≤30-day batches. */
  expiring?: { expired: number; soon: number; names: string[] };
}

/** Barcodes (backend services/barcodes.py). */
export interface LabelLine { item_id: string; variant_id: string | null; name: string; variant_label: string; company: boolean }
export interface LabelOptions {
  stock_in: { id: string; bill_no: string | null; created_at: string; labels: number } | null;
  no_code: number;
  shop_name: string;
  lines: LabelLine[];
}
export interface PrintLabel { code: string; name: string; variant_label: string; price_paise: number | null; qty: number }
export interface ScanResult {
  catalog_item_id: string; variant_id: string | null; name: string; variant_label: string; code: string; price_paise: number | null;
}

/** Expenses (backend services/expenses.py). */
export type ExpenseCategory = "rent" | "salary" | "electricity" | "transport" | "food" | "packing" | "other";
export type ExpenseMethod = "cash" | "upi" | "bank" | "card";
export interface Expense {
  id: string; day: string; label: string; amount_paise: number; category: ExpenseCategory; method: ExpenseMethod;
  spent_by: string | null; repeat_id: string | null; category_label: string; method_label: string; has_bill: boolean;
}
export interface ExpenseRepeat {
  id: string; category: ExpenseCategory; label: string; amount_paise: number; method: ExpenseMethod; day_of_month: number; active: boolean;
}
export interface ExpensesMonth {
  month: string; month_label: string; is_current: boolean;
  expenses: Expense[];
  auto: { key: string; label: string; amount_paise: number; note: string; in_profit: boolean }[];
  repeats: ExpenseRepeat[];
  /** Left out (with every other amount) while "Only I can see cost price and profit" hides costs from this login. */
  profit?: { sales_paise: number; refunds_paise: number; cogs_paise: number; expenses_paise: number; profit_paise: number };
  costs_hidden?: boolean;
}

/** Stock count (backend services/stock_counts.py). */
export type CountReason = "damaged" | "lost" | "count_wrong" | "found" | "other";
export interface CountLine {
  id: string; catalog_item_id: string; variant_id: string | null; section: string | null; system_qty: number; counted_qty: number;
  counted_by_name: string | null; counted_at: string; reason: CountReason | null; name: string; variant_label: string;
  difference: number; value_paise: number;
}
export interface StockCountRow {
  id: string; place_id: string; place?: string | null; status: "open" | "paused" | "finished" | "cancelled"; sections: string[];
  started_by_name: string | null; started_at: string; finished_at?: string | null; finished_by_name?: string | null;
  loss_paise?: number; gain_paise?: number;
}
export interface StockCountFull extends StockCountRow {
  lines: CountLine[];
  cards: {
    counted: number; total: number; match: number; not_counted: number; counters: string[];
    less: { items: number; pieces: number; value_paise: number }; more: { items: number; pieces: number; value_paise: number };
  };
  not_counted: { catalog_item_id: string; variant_id: string | null; name: string; variant_label: string; system_qty: number }[];
  missing_reasons: number;
}
export interface StockCountsView {
  places: { id: string; name: string; bills_from: boolean }[];
  open: StockCountRow[];
  finished: StockCountRow[];
  count: StockCountFull | null;
}
export interface StockCorrection {
  name: string; variant_label: string; delta: number; reason: string; note: string | null; by: string | null; at: string;
}

/** Batches & expiry (backend services/stock_batches.py). */
export type BatchBucket = "expired" | "soon" | "later" | "fine";
export interface StockBatch {
  id: string;
  catalog_item_id: string;
  variant_id: string | null;
  place_id: string;
  batch_no: string;
  expiry_date: string | null;
  quantity: number;
  cost_paise: number | null;
  supplier_id: string | null;
  discount_pct: number;
  sell_first: boolean;
  name: string;
  variant_label: string;
  bucket: BatchBucket;
  value_paise: number;
  value_at: "cost" | "price";
  supplier: string | null;
  place: string | null;
  returnable: boolean;
}
export interface BatchesOverview {
  batches: StockBatch[];
  cards: Record<BatchBucket | "returnable", { batches: number; value_paise: number }>;
  tracked_items: number;
  today: string;
  suppliers: string[];
}
export interface SellableBatch {
  id: string;
  variant_id: string | null;
  batch_no: string;
  expiry_date: string | null;
  quantity: number;
  discount_pct: number;
  sell_first: boolean;
  label: string;
  bucket: BatchBucket;
}

export interface AdvanceRule {
  kind: "none" | "percent" | "fixed";
  value: number;
  min_total_paise: number;
}

export interface NewQuoteInput {
  lead_id?: string;
  phone?: string;
  name?: string;
  items: { catalog_item_id?: string; variant_id?: string | null; name?: string; qty: number; unit_price_paise?: number }[];
  discount_paise: number;
  valid_until?: string;
  advance: { kind: "rule" | "none" | "percent" | "fixed"; value?: number };
  ready_in_days?: number | null;
  notes?: string;
  send: boolean;
}

export interface OrderMessageResult {
  sent: boolean;
  via: "text" | "template" | null;
  share_url: string | null;
  text: string;
  reason: "no_phone" | "opted_out" | "whatsapp_not_connected" | "outside_24h_no_template" | "send_failed" | null;
}

export type OrderSendResult = OrderMessageResult & { order: OrderDetail };

export interface NewBillVariant {
  id: string;
  size: string | null;
  colour: string | null;
  stock: number;
  price_paise: number | null;
  label: string;
}

export interface NewBillItem {
  id: string;
  name: string;
  kind: string;
  group: string | null;
  price_paise: number | null;
  gst_rate: number | null;
  stock: number | null;
  /** Batches & expiry on: the bill line shows (and can change) the batch. */
  tracks_batches?: boolean;
  /** The item's own advance (null = the shop's rule). */
  advance_rule?: { kind: "none" | "percent" | "fixed"; value: number } | null;
  variants: NewBillVariant[];
}

export interface NewBillOptions {
  items: NewBillItem[];
  team: { id: string; name: string }[];
  prices_include_gst: boolean;
  gstin_set: boolean;
  /** Older servers leave it out: read as "regular". */
  gst_type?: "regular" | "composition" | "none";
}

export interface NewBillInput {
  mode: "now" | "later";
  phone?: string;
  name?: string;
  items: { catalog_item_id: string; variant_id?: string | null; qty: number; batch_id?: string | null }[];
  discount_paise: number;
  bill_type: "gst" | "simple";
  gstin?: string;
  business?: string;
  sold_by?: string | null;
  sold_by_ai?: boolean;
  method: "cash" | "upi" | "card" | "link";
  advance_paise?: number;
  handover?: "pickup" | "courier";
  ready_by?: string;
  notes?: string;
  /** v9.2 #74: "send once" key made on the device (offline billing). */
  client_ref?: string;
  /** v9.2 P77 "Add to this bill": an older order of this customer and its whole balance (both or neither). */
  settle_order_id?: string;
  settle_paise?: number;
  /** Sent later from the offline queue (the server saves it and reports an old balance it couldn't take). */
  queued?: boolean;
}

/** P77: what happened to the older order's balance added to a bill. */
export interface PreviousBalanceResult {
  order_id: string;
  order_label: string | null;
  paise: number;
  status: "settled" | "already" | "failed";
  reason?: string;
}

export interface NewBillResult {
  order: OrderDetail;
  message: OrderMessageResult | null;
  payment_link: string | null;
  stock_short: { name: string; available: number }[];
  stock_warnings: { name: string; available: number | null }[];
  /** True when this bill was already made by an earlier try with the same client_ref. */
  repeated?: boolean;
  previous_balance?: PreviousBalanceResult;
}

export interface OrderTemplatesSetup {
  connected: boolean;
  templates: { key: "bill" | "update" | "reminder"; name: string; body: string; status: string }[];
}

export interface CatalogVariantsGrid {
  sizes: string[];
  colours: string[];
  variants: { id: string; size: string | null; colour: string | null; stock_quantity: number; price_paise: number | null; sort_order: number }[];
}

export interface PublicBill {
  business: { legal_name: string; address: string; city: string; state: string; pincode: string; gstin: string; phone: string; email: string };
  bill_type: "gst" | "simple";
  invoice_number: string | null;
  invoice_date: string;
  order_label: string;
  customer: { name: string | null; phone: string | null; business: string | null; gstin: string | null };
  lines: { name: string; variant: string | null; qty: number; unit_price_paise: number; gst_rate: number | null; amount_paise: number }[];
  subtotal_paise: number;
  discount_paise: number;
  gst_paise: number;
  cgst_paise: number;
  sgst_paise: number;
  igst_paise: number;
  prices_include_gst: boolean;
  total_paise: number;
  paid_paise: number;
  balance_paise: number;
  cancelled: boolean;
  refunded_paise: number;
  pay_link: string | null;
  /** Set while the quote is open: the page shows Accept. */
  quote: { valid_until: string | null; expired: boolean; advance_paise: number; ready_in_days: number | null } | null;
  /** "Tue 12 Jan, 11:00 AM": the visit after this one, when staff saved it. */
  next_visit?: string | null;
}

/** The customer accepts a quote from its page. */
export async function acceptPublicQuote(token: string): Promise<{ status: "accepted" | "already" | "expired" | "closed"; payment_link: string | null; advance_paise: number }> {
  const res = await fetch(`${API_URL}/api/v1/public/bills/${encodeURIComponent(token)}/accept`, { method: "POST" });
  if (!res.ok) throw new Error("Couldn't accept the quote. Try again.");
  return res.json();
}

/** The customer's bill page: public, by its secret link, no sign-in. */
export async function fetchPublicBill(token: string): Promise<PublicBill | null> {
  const res = await fetch(`${API_URL}/api/v1/public/bills/${encodeURIComponent(token)}`);
  if (res.status === 404) return null;
  if (!res.ok) throw new Error("Couldn't load the bill");
  return res.json();
}

/* ── Asked but out of stock ─────────────────────────────────────────────────── */

export type BackInStockLanguage = "en" | "ta" | "tanglish";
export type BackInStockTemplateStatus = "MISSING" | "PENDING" | "APPROVED" | "REJECTED" | string;

export interface BackInStockMessage {
  language: BackInStockLanguage;
  /** {{1}} name, {{2}} shop, {{3}} item, {{4}} price. */
  body: string;
  /** false = still the language's starting words. */
  edited: boolean;
}

export interface StockAskRow {
  catalog_item_id: string;
  variant_id: string | null;
  name: string;
  variant_label: string | null;
  /** People who asked in the period. */
  asked: number;
  /** Their price when they asked, added up. */
  missed_paise: number;
  /** Waiting for a "back in stock" message (any age). */
  waiting: number;
  last_asked_at: string | null;
  in_stock: boolean;
  stock: number | null;
}

export interface StockAsks {
  days: number;
  people_asked: number;
  missed_paise: number;
  waiting: number;
  rows: StockAskRow[];
  message: BackInStockMessage;
  starting_bodies: Record<BackInStockLanguage, string>;
  template_status: BackInStockTemplateStatus;
}

export interface BackInStockResult {
  sent: number;
  /** Outside 24 hours with no approved template yet: still waiting. */
  not_reachable: number;
  /** Didn't want a message, opted out, or no phone. */
  skipped: number;
}

/* ── Shop files ─────────────────────────────────────────────────────────────── */

export type ShopFileKind = "image" | "video" | "document";

export interface ShopFile {
  id: string;
  title: string;
  kind: ShopFileKind;
  mime_type: string;
  size_bytes: number;
  pages: number | null;
  catalog_item_id: string | null;
  item_name?: string | null;
  /** The business's own words for when the AI sends it; empty = the AI never sends it. */
  send_when: string | null;
  ai_enabled: boolean;
  sent_count: number;
  sent_this_month?: number;
  url: string | null;
  created_at: string;
}

export interface ShopFilesView {
  files: ShopFile[];
  no_photo: { count: number; items: { id: string; name: string }[] };
  most_sent: { id: string; title: string; count: number }[];
  limits: Record<ShopFileKind, number>;
}

/* ── Purchases & suppliers ──────────────────────────────────────────────────── */

export type SupplierPayMethod = "cash" | "upi" | "bank" | "cheque";
export type PurchaseOrderStatus = "draft" | "sent" | "confirmed" | "part_received" | "received" | "cancelled";
export type DamagedAction = "replace" | "less_on_bill" | "discount";

export interface Supplier {
  id: string;
  name: string;
  phone: string | null;
  city: string | null;
  gstin: string | null;
  supplies: string | null;
}

export interface SupplierRow extends Supplier {
  bought_this_month_paise: number;
  owe_paise: number;
  due_date: string | null;
  overdue_days: number;
}

export interface SuppliersView {
  suppliers: SupplierRow[];
  bought_this_month_paise: number;
  bought_from: number;
  owe_paise: number;
  owe_to: number;
  /** Stock on hand at cost price. */
  stock_value_paise?: number;
  low_stock: number;
}

export interface SupplierInput {
  name: string;
  phone?: string;
  city?: string;
  gstin?: string;
  supplies?: string;
}

export interface PurchaseOptionItem {
  id: string;
  name: string;
  gst_rate: number;
  cost_price_paise: number | null;
  stock: number | null;
  /** Batches & expiry on: stock in asks batch no. + expiry. */
  tracks_batches?: boolean;
  variants: { id: string; label: string; stock: number; cost_price_paise: number | null }[];
}

export interface PurchaseOptions {
  items: PurchaseOptionItem[];
  places: { id: string; name: string; kind: string; bills_from: boolean }[];
  suppliers: Supplier[];
}

export interface ReorderSuggestion {
  catalog_item_id: string;
  variant_id: string | null;
  name: string;
  variant_label: string | null;
  stock: number;
  sold_30d: number;
  on_order: number;
  suggested: number;
  last_cost_paise: number | null;
  gst_rate: number;
}

export interface PurchaseOrderLine {
  id: string;
  catalog_item_id: string;
  variant_id: string | null;
  label: string;
  qty_ordered: number;
  qty_received: number;
  unit_cost_paise: number;
  gst_rate: number;
}

export interface PurchaseOrder {
  id: string;
  po_number: string;
  status: PurchaseOrderStatus;
  supplier: Supplier;
  supplier_id: string;
  need_by: string | null;
  place_id: string | null;
  note: string | null;
  items_paise: number;
  gst_paise: number;
  total_paise: number;
  sent_at: string | null;
  sent_via: "text" | "template" | "share" | null;
  confirmed_at: string | null;
  date_change_asked_at: string | null;
  lines: PurchaseOrderLine[];
  message: { text: string; values: string[] };
}

export interface PurchaseOrderInput {
  supplier_id: string;
  need_by: string | null;
  place_id: string | null;
  note?: string;
  lines: { catalog_item_id: string; variant_id: string | null; qty: number; unit_cost_paise: number; gst_rate: number }[];
}

export interface PurchaseSendResult {
  sent: boolean;
  via: "text" | "template" | null;
  share_url: string | null;
  reason: string | null;
}

export interface PurchaseOrderRow {
  id: string;
  po_number: string;
  status: PurchaseOrderStatus;
  supplier_name: string | null;
  items_text: string;
  ordered: number;
  received: number;
  total_paise: number;
  sent_at: string | null;
  sent_via: string | null;
  need_by: string | null;
  late_days: number;
  confirmed_at: string | null;
  date_change_asked_at: string | null;
}

export interface PurchaseOrdersView {
  orders: PurchaseOrderRow[];
  open: { count: number; paise: number };
  coming_this_week: { count: number; suppliers: string[] };
  late: { count: number; first: [string, number] | null };
  to_reorder: { count: number; names: string[] };
  short_or_damaged: { pieces: number; claim_paise: number };
  template_status: string;
}

export interface StockInLineInput {
  catalog_item_id: string;
  variant_id: string | null;
  purchase_order_line_id?: string | null;
  qty_good: number;
  qty_damaged: number;
  damaged_action: DamagedAction | null;
  unit_cost_paise: number;
  gst_rate: number;
  /** Batches & expiry items only. */
  batch_no?: string;
  expiry_date?: string;
  /** A size/colour from the bill photo that the item doesn't have yet (made on Save). */
  new_size?: string;
  new_colour?: string;
}

export interface StockInInput {
  /** One per Save on the screen: a double click or retry never adds the stock twice. */
  request_id: string;
  supplier_id: string | null;
  supplier_name?: string;
  purchase_order_id?: string | null;
  bill_no: string;
  bill_date: string;
  supplier_gstin: string;
  place_id: string | null;
  received_by: string;
  pay_status: "paid" | "part" | "later";
  paid_paise?: number;
  pay_method?: SupplierPayMethod;
  due_date?: string | null;
  lines: StockInLineInput[];
}

export interface StockInResult {
  id: string;
  total_paise: number;
  pieces_in: number;
  damaged_aside: number;
  waiting: { catalog_item_id: string; variant_id: string | null; people: number }[];
}

export interface StockInRow {
  id: string;
  supplier_name: string | null;
  bill_no: string | null;
  bill_date: string;
  total_paise: number;
  gst_paise: number;
  pay_status: "paid" | "part" | "later";
  purchase_order_id: string | null;
  created_at: string;
}

export interface BillRead {
  supplier_id: string | null;
  supplier_name: string | null;
  bill_no: string | null;
  bill_date: string | null;
  supplier_gstin: string | null;
  lines: {
    read_name: string;
    catalog_item_id: string | null;
    variant_id: string | null;
    /** A size/colour the bill has but the item doesn't yet: added under the item on Save. */
    new_variant?: { size: string | null; colour: string | null } | null;
    /** Read from the photo; only filled for items that track batches. */
    batch_no?: string | null;
    expiry?: string | null;
    label: string | null;
    qty_good: number;
    unit_cost_paise: number;
    gst_rate: number;
  }[];
}

/* ── Upload price list ──────────────────────────────────────────────────────── */

export interface PriceListRowInput {
  name: string;
  size: string | null;
  colour: string | null;
  /** Rupees as typed ("10500"). */
  price: string | null;
  gst_rate: string | null;
  hsn: string | null;
  stock: string | null;
  group: string | null;
}

export interface PriceListRow {
  row: number;
  name: string;
  size: string | null;
  colour: string | null;
  price_paise: number | null;
  gst_rate: number | null;
  hsn: string | null;
  stock: number | null;
  group: string | null;
  status: "new" | "new_size" | "update" | "same" | "problem";
  changes: ("price" | "gst" | "hsn" | "stock")[];
  problems: string[];
  current: { price_paise: number | null; stock: number | null; gst_rate: number | null; hsn: string | null } | null;
}

export interface PriceListPreview {
  rows: PriceListRow[];
  counts: Record<"new" | "new_size" | "update" | "same" | "problem", number>;
}

export interface PriceListResult {
  new_items: number;
  new_sizes: number;
  updated: number;
  skipped: number;
}
