import type { SmsReportSummary } from "@/lib/api";

/**
 * SMS read live from the operator (Bulk9): the whole account's totals and each message in its raw log.
 * The raw log holds every SMS on the account, Anril's own sends included; Anril tags its sends in udf1
 * (the message row id, or "otp:<id>" for Anril OTP codes), so an untagged row came from the client's
 * own app through the API key.
 */

export type ApiOutcome = "delivered" | "failed" | "waiting";

export interface ProviderTotals {
  sent: number;
  delivered: number;
  failed: number;
  waiting: number;
}

export interface ApiLogRow {
  key: string;
  requestId: string;
  mobile: string;
  sender: string;
  /** ISO time the operator took it, or null. */
  sentAt: string | null;
  /** ISO time of the phone receipt, or null. */
  deliveredAt: string | null;
  outcome: ApiOutcome;
  /** "anril" = sent by Anril (campaign or OTP); "app" = the client's own app via the API key. */
  source: "anril" | "app";
  /** Operator status and its description, raw: the plain-English reason comes from dltReason(). */
  status: string;
  reason: string;
}

const num = (v: unknown) => Number(v) || 0;

/** The operator's own count for the whole SMS account, or null when it could not be read. */
export function providerTotals(bulk9: SmsReportSummary["bulk9"]): ProviderTotals | null {
  const data = bulk9 && typeof bulk9 === "object" ? (bulk9 as Record<string, unknown>).data : null;
  if (!data || typeof data !== "object" || Array.isArray(data)) return null;
  const d = data as Record<string, unknown>;
  return {
    sent: num(d.sent),
    delivered: num(d.delivered),
    failed: num(d.failed) + num(d.blocked) + num(d.error),
    waiting: num(d.pending),
  };
}

/**
 * SMS on the account that Anril did not send: operator total minus the Anril SMS the operator accepted and
 * Anril OTP codes, never below 0. `anrilSent` is the fallback for an older backend without `at_operator`;
 * it over-counts (it includes rows Anril stopped itself), so it can only hide API sends, never invent them.
 */
export function apiSentCount(summary: SmsReportSummary | null | undefined, anrilSent: number): number {
  const acct = providerTotals(summary?.bulk9 ?? null);
  if (!acct) return 0;
  const otp = (summary?.daily ?? []).reduce((total, d) => total + num(d.otp), 0);
  const anril = typeof summary?.at_operator === "number" ? summary.at_operator : anrilSent;
  return Math.max(0, acct.sent - anril - otp);
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Anril's own tag in udf1: a message row id, or "otp:<id>". Anything else (usually empty) is the client's app. */
export function isAnrilTag(udf1: unknown): boolean {
  const tag = typeof udf1 === "string" ? udf1.trim() : "";
  return UUID.test(tag) || tag.toLowerCase().startsWith("otp:");
}

/** Bulk9 timestamps are Unix seconds (number or string); "sent_time" text is UTC, so it is never used. */
function epochIso(v: unknown): string | null {
  const s = num(v);
  return s > 0 ? new Date(s * 1000).toISOString() : null;
}

const text = (v: unknown) => (v == null ? "" : String(v).trim());

/**
 * Sorts one operator status into delivered / failed / waiting.
 * `status` is Bulk9's word ("Delivered", ...); `description` its detail ("Delivered successfully", a DLT code...).
 */
// Same words as the backend's sms_delivery.classify(), so this table and Anril's own rows never disagree.
const DELIVERED = new Set(["delivered", "delivrd", "success"]);
const FAILED = new Set(["failed", "undelivered", "undeliv", "rejected", "expired", "blocked", "error", "dnd"]);

export function apiOutcome(status: string, description: string): ApiOutcome {
  // The status decides; the description only stands in when the operator sent no status at all.
  const word = (status.trim() || description.trim()).toLowerCase();
  if (DELIVERED.has(word) || word.startsWith("delivered")) return "delivered";
  if (FAILED.has(word)) return "failed";
  // Pending words ("sent", "submitted"...) and any word not seen before: still on the way. The Details cell
  // prints the raw word, so an unknown failure is visible rather than hidden behind "waiting".
  return "waiting";
}

export function toApiLogRow(raw: Record<string, unknown>, index: number): ApiLogRow {
  const status = text(raw.status);
  const reason = text(raw.status_description) || text(raw.failure_reason) || text(raw.description);
  const requestId = text(raw.request_id);
  const mobile = text(raw.mobile);
  return {
    key: `${requestId}:${mobile}:${index}`,
    requestId,
    mobile,
    sender: text(raw.sender_id),
    sentAt: epochIso(raw.sent_timestamp),
    deliveredAt: epochIso(raw.delivery_timestamp),
    outcome: apiOutcome(status, reason),
    source: isAnrilTag(raw.udf1) ? "anril" : "app",
    status,
    reason,
  };
}

/** How many rows of each outcome, for the filter chips. */
export function outcomeCounts(rows: ApiLogRow[]): Record<ApiOutcome, number> {
  const out: Record<ApiOutcome, number> = { delivered: 0, failed: 0, waiting: 0 };
  for (const r of rows) out[r.outcome] += 1;
  return out;
}
