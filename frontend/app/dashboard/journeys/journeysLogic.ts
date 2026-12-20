import type { Journey, JourneyBody, JourneyHistoryRow, JourneyStep, JourneyTrigger, LeadJourney } from "@/lib/journeysApi";
import { formatDate } from "@/lib/utils";
import { HISTORY_STATUS, formatSentIst, splitMinutes, type WaitUnit } from "../leads/leadReplyLogic";

/** Journeys page logic (docs/plans/journeys-page-step-2.md, B2). Rules and words match services/journeys.py. */

export const MAX_STEPS = 5;
export const MAX_NAME = 80;
export const MAX_TEXT = 1000;
export const MAX_WAIT_MINUTES = 400 * 24 * 60;
export const MAX_SKIP_HOURS = 30 * 24;
/** The star request (services/customer_feedback.py TEMPLATE_NAME). */
export const STAR_REQUEST_TEMPLATE = "feedback_ask";

export const TRIGGER_LABELS: Record<JourneyTrigger, string> = {
  booking_came: "A booking is marked Came",
  booking_no_show: "A booking is marked Didn't come",
};
export const TRIGGER_SHORT: Record<JourneyTrigger, string> = {
  booking_came: "Marked Came",
  booking_no_show: "Marked Didn't come",
};

const UNIT_MINUTES: Record<WaitUnit, number> = { minutes: 1, hours: 60, days: 1440 };

export interface DraftStep {
  wait: string;
  unit: WaitUnit;
  kind: "text" | "template";
  text: string;
  template: string;
  backup: string;
  canWait: boolean;
  skipOn: boolean;
  skipTemplate: string;
  skipHours: string;
}

export interface JourneyDraft {
  name: string;
  trigger: JourneyTrigger;
  services: string[];
  stopReply: boolean;
  stopBooked: boolean;
  enabled: boolean;
  steps: DraftStep[];
}

/** A wait is a whole number of units, from 0 minutes to 400 days. Null = not valid yet. */
export function waitToMinutes(wait: string, unit: WaitUnit): number | null {
  if (!/^\d+$/.test(wait.trim())) return null;
  const minutes = Number(wait) * UNIT_MINUTES[unit];
  return minutes <= MAX_WAIT_MINUTES ? minutes : null;
}

export function newStep(): DraftStep {
  return { wait: "1", unit: "days", kind: "text", text: "", template: "", backup: "", canWait: true,
    skipOn: false, skipTemplate: "", skipHours: "24" };
}

export function newDraft(seed: Partial<JourneyDraft> = {}): JourneyDraft {
  return { name: "", trigger: "booking_came", services: [], stopReply: false, stopBooked: true, enabled: false,
    steps: [newStep()], ...seed };
}

function stepFrom(s: JourneyStep): DraftStep {
  const { wait, unit } = s.delay_minutes === 0 ? { wait: "0", unit: "minutes" as WaitUnit } : splitMinutes(s.delay_minutes);
  return {
    wait, unit,
    kind: s.message_type,
    text: s.message_content ?? "",
    template: s.template_name ?? "",
    backup: s.fallback_template_name ?? "",
    canWait: s.can_wait !== false,
    skipOn: Boolean(s.skip_if_sent),
    skipTemplate: s.skip_if_sent?.template_name ?? "",
    skipHours: String(s.skip_if_sent?.hours ?? 24),
  };
}

export function draftFromJourney(j: Journey): JourneyDraft {
  return {
    name: j.name,
    trigger: j.trigger,
    services: j.trigger_filter?.service_ids ?? [],
    stopReply: j.stop_on_reply,
    stopBooked: j.stop_on_booked,
    enabled: j.enabled,
    steps: (j.steps ?? []).map(stepFrom),
  };
}

/** `varsFor(template)`: the values for that template's placeholders (same rule as Lead Reply follow-ups). */
export function draftToBody(d: JourneyDraft, varsFor: (templateName: string) => string[]): JourneyBody {
  return {
    name: d.name.trim(),
    trigger: d.trigger,
    trigger_filter: d.services.length ? { service_ids: d.services } : {},
    stop_on_reply: d.stopReply,
    stop_on_booked: d.stopBooked,
    enabled: d.enabled,
    steps: d.steps.map((s) => {
      const text = s.kind === "text";
      return {
        delay_minutes: waitToMinutes(s.wait, s.unit) ?? 0,
        message_type: s.kind,
        message_content: text ? s.text.trim() : null,
        template_name: text ? null : s.template || null,
        template_variables: text ? null : s.template ? varsFor(s.template) : null,
        fallback_template_name: text ? s.backup || null : null,
        fallback_template_variables: text && s.backup ? varsFor(s.backup) : null,
        can_wait: s.canWait,
        skip_if_sent: s.skipOn && s.skipTemplate ? { template_name: s.skipTemplate, hours: Number(s.skipHours) } : null,
      };
    }),
  };
}

export type DraftProblem = { step: number | null; message: string };

/** The first thing the server would refuse, in its words; null when the journey can be saved. */
export function firstProblem(d: JourneyDraft): DraftProblem | null {
  const name = d.name.trim();
  if (!name || name.length > MAX_NAME) return { step: null, message: `Give the journey a name of up to ${MAX_NAME} characters` };
  if (!d.steps.length) return { step: null, message: "Add at least one step" };
  if (d.steps.length > MAX_STEPS) return { step: null, message: `A journey can have up to ${MAX_STEPS} steps` };
  for (let i = 0; i < d.steps.length; i++) {
    const s = d.steps[i];
    const n = i + 1;
    const bad = (message: string) => ({ step: n, message });
    if (waitToMinutes(s.wait, s.unit) === null) return bad(`Step ${n}: each wait must be from 0 minutes to 400 days`);
    if (s.kind === "template") {
      if (!s.template) return bad(`Step ${n}: pick an approved template`);
    } else {
      const text = s.text.trim();
      if (!text) return bad(`Step ${n} needs a message`);
      if (text.length > MAX_TEXT) return bad(`Step ${n}: keep the message under ${MAX_TEXT} characters`);
      if (!s.backup) return bad(`Step ${n}: add a backup template for customers who haven't written in 24 hours`);
    }
    if (s.skipOn) {
      if (!s.skipTemplate) return bad(`Step ${n}: pick the template that makes this step skip`);
      const h = /^\d+$/.test(s.skipHours.trim()) ? Number(s.skipHours) : 0;
      if (h < 1 || h > MAX_SKIP_HOURS) return bad(`Step ${n}: the skip window is from 1 to ${MAX_SKIP_HOURS} hours`);
    }
  }
  return null;
}

/** Ready-made journeys that work with today's starts. "Use this" opens the editor with one filled in. */
export const PRESETS: { key: string; title: string; summary: string; build: () => JourneyDraft }[] = [
  {
    key: "next_day_checkin",
    title: "Next-day check-in",
    summary: "Marked Came → wait 1 day → ask how they are. Skips if the star request went that day.",
    build: () => newDraft({
      name: "Next-day check-in",
      trigger: "booking_came",
      steps: [{ ...newStep(), wait: "1", unit: "days", kind: "text",
        text: "Hi, thank you for visiting us yesterday. How are you feeling today?",
        skipOn: true, skipTemplate: STAR_REQUEST_TEMPLATE, skipHours: "24" }],
    }),
  },
  {
    key: "missed_you",
    title: "Missed you",
    summary: "Marked Didn't come → wait 2 hours → send a template to pick a new time.",
    build: () => newDraft({
      name: "Missed you",
      trigger: "booking_no_show",
      steps: [{ ...newStep(), wait: "2", unit: "hours", kind: "template" }],
    }),
  },
];

/** On the board but waiting for new starts (build steps 3–4). Shown without a button. */
export const COMING_LATER: { title: string; summary: string }[] = [
  { title: "6-month recall", summary: "6 months after the last visit" },
  { title: "Abandoned cart", summary: "1 hour after items are left in the cart" },
  { title: "Asked the price, didn't buy", summary: "2 days after they ask the price" },
  { title: "Birthday wish", summary: "9 AM on their birthday" },
  { title: "Reorder reminder", summary: "When the item usually runs out" },
  { title: "Exchange window", summary: "2 days before the exchange window ends" },
  { title: "Offer ending", summary: "6 hours before an offer they looked at ends" },
];

/** Where a customer is in a journey: the chat panel card and Who's in it. `steps` 0 = not known (an older version). */
export function nextStepText(r: Pick<LeadJourney, "status" | "step" | "steps" | "next_at" | "hold_until" | "stop_words" | "finished_at">): string {
  const when = r.finished_at ? ` ${formatDate(r.finished_at, { short: true })}` : "";
  if (r.status === "finished") return `Finished${when}`;
  if (r.status === "stopped") return `Stopped${when}${r.stop_words ? `: ${r.stop_words}` : ""}`;
  const at = r.steps ? `Step ${r.step} of ${r.steps}` : `Step ${r.step}`;
  if (r.hold_until) return `${at} · held till ${formatSentIst(r.hold_until)}`;
  return r.next_at ? `${at} · next ${formatSentIst(r.next_at)}` : at;
}

/** One History line: "Step 1: Sent · Your text · reason". */
export function historyText(h: Pick<JourneyHistoryRow, "step_index" | "status" | "what" | "reason">): string {
  return [`Step ${h.step_index + 1}: ${HISTORY_STATUS[h.status]?.label ?? h.status}`, h.what, h.reason].filter(Boolean).join(" · ");
}
