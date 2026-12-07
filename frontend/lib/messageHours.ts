import { apiFetch } from "@/lib/api";

/**
 * Settings > "Messages go out" (backend services/message_hours.py).
 * When AUTOMATIC messages may go. Replies, OTPs and messages the owner schedules ignore it.
 * Times are India time (IST). days: 0 = Mon ... 6 = Sun.
 */
export interface MessageHours {
  on: boolean;
  days: number[];
  start: string;
  end: string;
}

export const DEFAULT_MESSAGE_HOURS: MessageHours = {
  on: true,
  days: [0, 1, 2, 3, 4, 5, 6],
  start: "09:00",
  end: "21:00",
};

export const DAY_LABELS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

/** The reason this setting can't be saved, or null. "Send any time" (on false) is always fine. */
export function validateMessageHours(h: MessageHours): string | null {
  if (!h.on) return null;
  if (h.days.length === 0) return "Pick at least one day";
  if (!h.start || !h.end) return "Pick a start and an end time";
  if (h.start === h.end) return "Start and end can't be the same";
  return null;
}

export function fetchMessageHours(): Promise<MessageHours> {
  return apiFetch<MessageHours>("/api/v1/settings/message-hours");
}

export function saveMessageHours(h: MessageHours): Promise<MessageHours> {
  return apiFetch<MessageHours>("/api/v1/settings/message-hours", {
    method: "PUT",
    body: JSON.stringify(h),
  });
}
