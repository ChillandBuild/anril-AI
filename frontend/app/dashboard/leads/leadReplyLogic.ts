/** Pure helpers for the Lead Reply follow-up builder: waits, the 24-hour rule, labels, request bodies. */
import type {
  FollowUpClock,
  LeadReplyFollowUp,
  LeadReplyFollowUpBody,
  LeadReplySourceKey,
  LeadReplyStep,
} from "@/lib/api";

export type WaitUnit = "minutes" | "hours" | "days";
export type StepKind = "ai" | "text" | "template";

export const MAX_STEPS = 5;
export const WINDOW_MINUTES = 24 * 60;
export const MAX_WAIT_MINUTES = 30 * 24 * 60;
export const HISTORY_PER_PAGE = 25;

const UNIT_MINUTES: Record<WaitUnit, number> = { minutes: 1, hours: 60, days: 1440 };

export const SEGMENTS = [
  { key: "A", label: "Hot" },
  { key: "B", label: "Warm" },
  { key: "C", label: "Cold" },
  { key: "D", label: "Not interested" },
] as const;

export const SOURCES: { key: LeadReplySourceKey; label: string; hint: string }[] = [
  { key: "whatsapp", label: "WhatsApp", hint: "messaged you directly" },
  { key: "meta_ads", label: "Meta Ads", hint: "chat from a Meta ad" },
  { key: "google_ads", label: "Google Ads", hint: "chat from a Google ad" },
  { key: "instant_forms", label: "Instant forms", hint: "Meta lead forms" },
  { key: "instagram", label: "Instagram", hint: "" },
  { key: "facebook", label: "Facebook", hint: "" },
  { key: "telegram", label: "Telegram", hint: "" },
  { key: "justdial", label: "JustDial", hint: "" },
  { key: "indiamart", label: "IndiaMART", hint: "" },
  { key: "website", label: "Website / API", hint: "" },
  { key: "upload", label: "Uploaded list", hint: "" },
];

export const PRESETS: { label: string; wait: string; unit: WaitUnit }[] = [
  { label: "30 min", wait: "30", unit: "minutes" },
  { label: "1 hour", wait: "1", unit: "hours" },
  { label: "2 hours", wait: "2", unit: "hours" },
  { label: "6 hours", wait: "6", unit: "hours" },
  { label: "1 day", wait: "1", unit: "days" },
  { label: "3 days", wait: "3", unit: "days" },
];

/** One step as the editor holds it: the wait is what was typed. */
export interface DraftStep {
  wait: string;
  unit: WaitUnit;
  kind: StepKind;
  text: string;
  template: string;
  backup: string;
}

export interface FollowUpDraft {
  name: string;
  enabled: boolean;
  segments: string[];
  sources: LeadReplySourceKey[];
  groupId: string;
  stopBooked: boolean;
  stopLost: boolean;
  clock: FollowUpClock;
  formIds: string[];
  steps: DraftStep[];
}

/** A step is a whole number of units, from 1 minute to 30 days. Null = not valid yet. */
export function waitToMinutes(wait: string, unit: WaitUnit): number | null {
  if (!/^\d+$/.test(wait.trim())) return null;
  const minutes = Number(wait) * UNIT_MINUTES[unit];
  return minutes >= 1 && minutes <= MAX_WAIT_MINUTES ? minutes : null;
}

/** Stored minutes back to the biggest unit that divides them evenly. */
export function splitMinutes(minutes: number): { wait: string; unit: WaitUnit } {
  if (minutes % 1440 === 0) return { wait: String(minutes / 1440), unit: "days" };
  if (minutes % 60 === 0) return { wait: String(minutes / 60), unit: "hours" };
  return { wait: String(minutes), unit: "minutes" };
}

/** Time from the lead's last message to each step. An invalid wait counts as 0 until it is fixed. */
export function cumulativeMinutes(waits: (number | null)[]): number[] {
  let total = 0;
  return waits.map((w) => (total += w ?? 0));
}

/** True while WhatsApp still lets us send free text (under 24 hours from the lead's last message). */
export const isInsideWindow = (cumMinutes: number): boolean => cumMinutes < WINDOW_MINUTES;

/** After 24 hours only a template can go, whatever was picked. */
export const effectiveKind = (kind: StepKind, cumMinutes: number): StepKind =>
  isInsideWindow(cumMinutes) ? kind : "template";

/** "30 min", "1 hour", "2 hours", "1 day", "1 day 6 h", "1 h 30 min". */
export function formatSpan(minutes: number): string {
  if (minutes < 60) return `${minutes} min`;
  const days = Math.floor(minutes / 1440);
  const hours = Math.floor((minutes % 1440) / 60);
  const mins = minutes % 60;
  if (days === 0 && mins === 0) return hours === 1 ? "1 hour" : `${hours} hours`;
  if (hours === 0 && mins === 0) return days === 1 ? "1 day" : `${days} days`;
  const parts: string[] = [];
  if (days) parts.push(days === 1 ? "1 day" : `${days} days`);
  if (hours) parts.push(`${hours} h`);
  if (mins) parts.push(`${mins} min`);
  return parts.join(" ");
}

export function segmentSummary(segments: string[]): string {
  if (segments.length === 0) return "Pick at least one";
  if (segments.length === SEGMENTS.length) return "All lead types";
  return SEGMENTS.filter((s) => segments.includes(s.key)).map((s) => s.label).join(", ");
}

export function sourceSummary(sources: string[]): string {
  if (sources.length === 0) return "Every source";
  return SOURCES.filter((s) => sources.includes(s.key)).map((s) => s.label).join(", ");
}

export function stopSummary(booked: boolean, lost: boolean): string {
  const parts = [booked && "Booked", lost && "Lost"].filter(Boolean);
  return parts.length ? parts.join(", ") : "Nothing";
}

export const HISTORY_STATUS: Record<string, { label: string; cls: string }> = {
  sent: { label: "Sent", cls: "text-emerald-700" },
  sent_fallback: { label: "Backup sent", cls: "text-emerald-700" },
  delivered: { label: "Delivered", cls: "text-emerald-700" },
  read: { label: "Read", cls: "text-emerald-700" },
  not_sent: { label: "Not sent", cls: "text-orange-700" },
  failed: { label: "Failed", cls: "text-red-700" },
  skipped_window: { label: "Skipped", cls: "text-amber-700" },
  waiting: { label: "Waiting", cls: "text-amber-700" },
  skipped: { label: "Skipped", cls: "text-ink-muted" },
};

/** "30 Nov, 6:40 pm" in India time. */
export function formatSentIst(iso: string): string {
  return new Date(iso).toLocaleString("en-IN", {
    day: "numeric",
    month: "short",
    hour: "numeric",
    minute: "2-digit",
    hour12: true,
    timeZone: "Asia/Kolkata",
  });
}

export function newStep(): DraftStep {
  return { wait: "2", unit: "hours", kind: "text", text: "", template: "", backup: "" };
}

export function newDraft(seed: Partial<FollowUpDraft> = {}): FollowUpDraft {
  return {
    name: "New follow-up",
    enabled: true,
    segments: ["A", "B", "C"],
    sources: [],
    groupId: "",
    stopBooked: true,
    stopLost: true,
    clock: "both",
    formIds: [],
    steps: [{ ...newStep(), wait: "1", kind: "ai" }],
    ...seed,
  };
}

export function draftFromFollowUp(fu: LeadReplyFollowUp): FollowUpDraft {
  return {
    name: fu.name,
    enabled: fu.enabled,
    segments: [...fu.target_segments],
    sources: [...fu.target_sources],
    groupId: fu.target_group_id ?? "",
    stopBooked: fu.stop_on_booked,
    stopLost: fu.stop_on_lost,
    clock: fu.clock,
    formIds: [...fu.target_form_ids],
    steps: fu.steps.map((s) => ({
      ...splitMinutes(s.delay_minutes),
      kind: s.message_type,
      text: s.message_content ?? "",
      template: s.template_name ?? "",
      backup: s.fallback_template_name ?? "",
    })),
  };
}

/** A template with two or more {{variables}} can't be filled in; one variable gets the lead's name. */
export function placeholderCount(body?: string | null): number {
  if (!body) return 0;
  const matches = body.match(/\{\{[^}]+\}\}/g);
  return matches ? new Set(matches).size : 0;
}

export type DraftProblem = { step: number; message: string };

/** The first thing the editor can already see is wrong, in plain words. The server checks the rest. */
export function firstProblem(draft: FollowUpDraft): DraftProblem | null {
  for (let i = 0; i < draft.steps.length; i++) {
    const st = draft.steps[i];
    if (waitToMinutes(st.wait, st.unit) === null) {
      return { step: i + 1, message: `Step ${i + 1}: use a whole number, from 1 minute up to 30 days` };
    }
  }
  return null;
}

/** The request body. `varsFor` gives the variables a template needs (the lead's name, or none). */
export function draftToBody(draft: FollowUpDraft, varsFor: (templateName: string) => string[]): LeadReplyFollowUpBody {
  const waits = draft.steps.map((st) => waitToMinutes(st.wait, st.unit));
  const cum = cumulativeMinutes(waits);
  const steps: LeadReplyStep[] = draft.steps.map((st, i) => {
    const kind = effectiveKind(st.kind, cum[i]);
    const backup = kind !== "template" && st.backup ? st.backup : null;
    return {
      delay_minutes: waits[i] ?? 0,
      message_type: kind,
      message_content: kind === "text" ? st.text : null,
      template_name: kind === "template" ? st.template || null : null,
      template_variables: kind === "template" && st.template ? varsFor(st.template) : null,
      fallback_template_name: backup,
      fallback_template_variables: backup ? varsFor(backup) : null,
    };
  });
  return {
    name: draft.name.trim(),
    enabled: draft.enabled,
    target_segments: draft.segments as LeadReplyFollowUpBody["target_segments"],
    target_sources: draft.sources,
    target_group_id: draft.groupId || null,
    stop_on_booked: draft.stopBooked,
    stop_on_lost: draft.stopLost,
    clock: draft.clock,
    target_form_ids: draft.formIds,
    steps,
  };
}

/** The words a follow-up ladder uses for "the moment step 1 counts from", the reach note and the footer. */
export type LadderOrigin = {
  top: string;
  after: string;
  pillAfter: string;
  backupLabel: string;
  reachNote?: string;
  footer?: string;
};

/** The ladder's top line for each clock. Shared by Lead Reply and campaigns. */
export const CLOCK_TOP: Record<FollowUpClock, string> = {
  last_reply: "Their last reply",
  our_last: "Our last message",
  both: "Their last reply or our last message, whichever came last",
};

/** The ladder's "after ..." wording for each clock. Shared by Lead Reply and campaigns. */
export const CLOCK_AFTER: Record<FollowUpClock, string> = {
  last_reply: "after their last reply",
  our_last: "after our last message",
  both: "after whichever came last",
};

const LEAD_REPLY_PILL: Record<FollowUpClock, string> = {
  last_reply: "their last message",
  our_last: "our last message",
  both: "whichever came last",
};

/** Lead Reply's ladder words for the clock the draft counts from. */
export function leadReplyOriginFor(clock: FollowUpClock): LadderOrigin {
  return {
    top: CLOCK_TOP[clock],
    after: CLOCK_AFTER[clock],
    pillAfter: LEAD_REPLY_PILL[clock],
    backupLabel: "Approved message if message hours push it past 24 hours",
  };
}
