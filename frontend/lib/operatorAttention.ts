// Types and small rules for the Admin console's Needs attention page (GET /api/v1/operator/attention).

export interface AttentionCounts {
  alerts_critical: number;
  alerts_warning: number;
  subscription_requests: number;
  password_help: number;
  sms_credits: number;
  setup_help: number;
}

export interface AttentionItem {
  kind: "alert" | "subscription_request" | "password_help" | "sms_credits" | "setup_help";
  severity: "critical" | "warning" | "info" | "request";
  title: string;
  detail: string;
  tenant_id: string | null;
  tenant_name: string | null;
  created_at: string | null;
  href: string;
}

export interface AttentionResponse {
  counts: AttentionCounts;
  items: AttentionItem[];
}

/** Where each kind of request is acted on. The backend sends the same links. */
export const ATTENTION_HREFS = {
  subscription_request: "/operator/subscription-requests",
  password_help: "/operator/password-help",
  sms_credits: "/operator/attention#sms-credits",
  setup_help: "/operator/clients",
} as const;

/** A link from the feed is followed only when it stays inside the Admin console, or is the Developer console's
 *  Schedulers page (failing jobs). */
export function isKnownAttentionHref(href: string): boolean {
  return href === "/operator" || href === "/developer/schedulers" || (href.startsWith("/operator/") && !href.startsWith("//"));
}

/** Where an item opens. Request kinds use the frontend's own map, so an older backend's links still land right. */
export function attentionHref(item: AttentionItem): string {
  if (item.kind !== "alert") return ATTENTION_HREFS[item.kind];
  return isKnownAttentionHref(item.href) ? item.href : "/operator";
}

export function attentionBadge(counts: AttentionCounts): string | null {
  const total = Object.values(counts).reduce((a, b) => a + b, 0);
  if (total === 0) return null;
  return total > 99 ? "99+" : String(total);
}
