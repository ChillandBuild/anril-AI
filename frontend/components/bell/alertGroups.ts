// Severity and day grouping for the bell's alert list. Pure logic (no React) so it can be unit-tested.
import { alertKindFor, type BellAlert } from "./alertKinds";

export type Severity = "urgent" | "normal" | "info";
export type DayLabel = "Today" | "Yesterday" | "Earlier this week";

/** Alerts that need action now. Other needs_you types (lead_replied, lead_assigned...) stay "normal". */
export const URGENT_TYPES = new Set([
  "handover_new",
  "hot_lead_waiting",
  "lead_hot",
  "booking_cancelled",
  "callback_late",
  "deal_double_payment",
  "intake_double_payment",
  "system_error",
  "sms_low_balance",
  "scheduled_template_failed",
  "intake_trigger_failed",
  "intake_bridge_auth_failed",
  "intake_astro_push_failed",
  "intake_reply_undelivered",
]);

export function severityFor(n: BellAlert): Severity {
  if (URGENT_TYPES.has(n.type)) return "urgent";
  const kind = alertKindFor(n.type);
  if (kind.icon === "info" || kind.action === null) return "info";
  return "normal";
}

const IST_DAY = new Intl.DateTimeFormat("en-CA", {
  timeZone: "Asia/Kolkata",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});

/** The India-time calendar day of a moment, as "YYYY-MM-DD". */
function istDay(d: Date): string {
  return IST_DAY.format(d);
}

/** Today / Yesterday / Earlier this week by India-time days, newest first, empty groups left out. */
export function groupByDay(items: BellAlert[], now: Date): { label: DayLabel; items: BellAlert[] }[] {
  const today = istDay(now);
  // India has no daylight saving, so 24 hours back is always the previous calendar day.
  const yesterday = istDay(new Date(now.getTime() - 24 * 60 * 60 * 1000));
  const buckets: Record<DayLabel, BellAlert[]> = { Today: [], Yesterday: [], "Earlier this week": [] };
  const sorted = [...items].sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime());
  for (const n of sorted) {
    const t = new Date(n.created_at);
    if (Number.isNaN(t.getTime())) continue;
    const day = istDay(t);
    // A clock slightly ahead of the server counts as today.
    if (day >= today) buckets.Today.push(n);
    else if (day === yesterday) buckets.Yesterday.push(n);
    else buckets["Earlier this week"].push(n);
  }
  return (["Today", "Yesterday", "Earlier this week"] as DayLabel[])
    .filter((label) => buckets[label].length > 0)
    .map((label) => ({ label, items: buckets[label] }));
}
