import type { CallbackJob } from "../types";

/** A callback job the Interested page asked the Dialer to hold on to for one lead. */
export type PinnedCallbackJob = { leadId: string; jobId: string };

/**
 * Which callback job the open lead is linked to, so the wrap-up closes the right row.
 * A job pinned for this same lead wins (tagged "pressed 1" rows are not in today's callbacks).
 * A job pinned for another lead is ignored. Otherwise the lead's first pending job from today's callbacks.
 */
export function pickCallbackJobId(
  selectedLeadId: string | null,
  pinned: PinnedCallbackJob | null,
  todayCallbacks: CallbackJob[],
): string | null {
  if (!selectedLeadId) return null;
  if (pinned && pinned.leadId === selectedLeadId) return pinned.jobId;
  const cb = todayCallbacks.find((c) => c.lead.id === selectedLeadId && c.status === "pending");
  return cb ? cb.id : null;
}
