// ── Types ───────────────────────────────────────────────────────────────────

/** The same people the 24h count holds, split by the hour they stop counting. 24 slots, oldest first. */
export type Hourly = { total: number[]; per_number: Record<string, number[]> };

export type QualityRating = "green" | "yellow" | "red";

export type NumberHealth = {
  state: "archived" | "meta_pending" | "resting" | "warming" | "active";
  meta_status: string | null;
  meta_code_verification: string | null;
  warm_up_day: number;
  warm_up_days: number;
  rest_day: number;
  rest_days: number;
  broadcast_cap: number | null;
  // Meta's measure: people sent a template outside their 24h window, last 24 hours.
  sent_24h?: number;
};

export type NumbersPool = {
  limit: number;
  used: number;
  meta_limit?: number | null;
  meta_sent_24h?: number;
  /** Who the 24h count is, by the hour they stop counting (24 slots, oldest first). */
  hourly?: Hourly;
  portfolio_name?: string | null;
};

export type PhoneNumber = {
  id: string;
  provider: "meta_cloud";
  number: string;
  display_name: string;
  role: "primary" | "standby" | "archived";
  status: "active" | "warming" | "restricted" | "archived";
  quality_rating: QualityRating | null;
  messaging_tier: number | null;
  warm_up_day: number;
  paused_outbound: boolean;
  meta_phone_number_id?: string | null;
  created_at: string;
  locked: boolean;
  meta_status?: string | null;
  meta_code_verification?: string | null;
  warm_up_started_at?: string | null;
  rested_since?: string | null;
  health?: NumberHealth;
  /** Why it can't be picked for Reach / for alerts and OTP right now (null = it can). */
  reach_block?: string | null;
  send_block?: string | null;
};

export const QUALITY_COLOR: Record<QualityRating, string> = {
  green: "bg-emerald-500",
  yellow: "bg-amber-500",
  red: "bg-red-500",
};

export const QUALITY_LABEL: Record<QualityRating, string> = {
  green: "High",
  yellow: "Medium",
  red: "Low",
};

// Meta's portfolio-level messaging limits (unique people per rolling 24h).
// The backend stores Meta's TIER_UNLIMITED as 1,000,000.
export const UNLIMITED_TIER = 1_000_000;

export function formatLimit(tier: number): string {
  return tier >= UNLIMITED_TIER ? "Unlimited" : tier.toLocaleString();
}

// "RATE_LIMITED" -> "Rate limited"
export function formatMetaStatus(status: string): string {
  const words = status.toLowerCase().replace(/_/g, " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export const WHATSAPP_MANAGER_URL = "https://business.facebook.com/wa/manage/phone-numbers/";

/** Meta's levels for the whole business, and how each one is reached from the level below. */
export const META_LEVELS: { limit: number; label: string; color: string; trigger: string; reach: "start" | "verify" | "half" }[] = [
  { limit: 250, label: "Starter", color: "bg-red-50 text-red-700 border-red-200", trigger: "Where every new portfolio starts", reach: "start" },
  { limit: 2_000, label: "Level 1", color: "bg-amber-50 text-amber-700 border-amber-200", trigger: "Verify your business, or deliver good-quality templates to 2,000 different people (outside the 24-hour reply window) in 30 days. Meta then reviews.", reach: "verify" },
  { limit: 10_000, label: "Level 2", color: "bg-blue-50 text-blue-700 border-blue-200", trigger: "Automatic: use half your limit in 7 days with high-quality messages", reach: "half" },
  { limit: 100_000, label: "Level 3", color: "bg-primary-50 text-primary-700 border-primary-200", trigger: "Automatic: same rule", reach: "half" },
  { limit: UNLIMITED_TIER, label: "Level 4", color: "bg-emerald-50 text-emerald-700 border-emerald-200", trigger: "Automatic: same rule", reach: "half" },
];
