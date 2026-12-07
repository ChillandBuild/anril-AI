import { apiFetch, getAuthHeaders } from "@/lib/api";

/** v9.2 #23 the red "WhatsApp disconnected" banner, and #24 the error page's one-time report. */

export type WhatsAppConnection = { disconnected: boolean; numbers: { id: string; name: string }[] };

export const connectionStatusApi = {
  whatsapp: () => apiFetch<WhatsAppConnection>("/api/v1/connection-status/whatsapp"),
};

/** Banner words: names the number when only one is down, never shows a phone number. */
export function disconnectedMessage(c: WhatsAppConnection): string {
  if (!c.disconnected) return "";
  if (c.numbers.length === 1) return `${c.numbers[0].name} is disconnected, so customers' messages are not reaching you.`;
  return "Some of your WhatsApp numbers are disconnected, so customers' messages are not reaching you.";
}

/** Who sees the banner: the owner, or someone allowed to change settings (they can fix it). */
export function canReconnect(role: string | null | undefined, permissions: string[] | undefined): boolean {
  return role === "owner" || (permissions ?? []).includes("settings.manage");
}

const REPORTED_KEY = "anril_error_reported";

/**
 * Tell Anril support an error page was shown: the error code and the page path only (the server hides ids and
 * drops the query string). By itself it goes once per browser session; the flag is set only when a signed-in send
 * is really tried, so a signed-out visit does not use it up. The "Tell Anril support" button passes `force` to send
 * now whatever the flag says (the server rate-limits). Never throws: the error page must still work.
 * "not_sent" = skipped, failed, signed out, or the server dropped it (`stored: false`).
 */
export async function reportClientError(
  digest: string | undefined,
  path: string,
  opts?: { force?: boolean },
): Promise<"sent" | "not_sent"> {
  try {
    if (!opts?.force && sessionStorage.getItem(REPORTED_KEY)) return "not_sent";
  } catch {
    /* storage blocked: still try to send */
  }
  try {
    // Signed out: nothing to send, and apiFetch would bounce the page to /login.
    if (!(await getAuthHeaders()).Authorization) return "not_sent";
    if (!opts?.force) {
      try {
        sessionStorage.setItem(REPORTED_KEY, "1");
      } catch {
        /* storage blocked: still send */
      }
    }
    const res = await apiFetch<{ ok?: boolean; stored?: boolean }>("/api/v1/client-errors", {
      method: "POST",
      body: JSON.stringify({ digest: digest ?? null, path }),
    });
    return res?.stored === true ? "sent" : "not_sent";
  } catch {
    return "not_sent";
  }
}
