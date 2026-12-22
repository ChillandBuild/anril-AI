import type { Journey, JourneyBody, JourneyHistoryRow, JourneyPriority, JourneyRun, JourneyStep, JourneyTrigger, LeadJourney } from "@/lib/journeysApi";
import { formatDate } from "@/lib/utils";
import { HISTORY_STATUS, formatSentIst, splitMinutes, type WaitUnit } from "../leads/leadReplyLogic";

/** Journeys page logic (docs/plans/journeys-page-step-2.md, B2). Rules and words match services/journeys.py. */

export const MAX_STEPS = 5;
export const MAX_NAME = 80;
export const MAX_TEXT = 1000;
export const MAX_WAIT_MINUTES = 400 * 24 * 60;
export const MAX_SKIP_HOURS = 30 * 24;
export const MAX_NOTE = 200;
export const MAX_HOURS_BEFORE = 168;
/** The star request (services/customer_feedback.py TEMPLATE_NAME). */
export const STAR_REQUEST_TEMPLATE = "feedback_ask";

export const TRIGGER_LABELS: Record<JourneyTrigger, string> = {
  booking_came: "A booking is marked Came",
  booking_no_show: "A booking is marked Didn't come",
  booking_paid: "A booking advance is paid",
  order_paid: "An order is paid",
  order_delivered: "An order is delivered",
  order_date_moved: "An order's date is moved later",
  item_asked: "Asks about an item",
  cart_left: "Leaves items in the cart",
  birthday: "It's their birthday",
  sale_ending_cart: "A sale ends soon and the item is in their cart",
  sale_ending_asked: "A sale ends soon on an item they asked about",
  coupon_unused: "A code ends soon and they haven't used it",
  next_visit_due: "Their next visit is tomorrow",
};
export const TRIGGER_SHORT: Record<JourneyTrigger, string> = {
  booking_came: "Marked Came",
  booking_no_show: "Marked Didn't come",
  booking_paid: "Advance paid",
  order_paid: "Order paid",
  order_delivered: "Order delivered",
  order_date_moved: "Date moved later",
  item_asked: "Asked about an item",
  cart_left: "Left the cart",
  birthday: "Birthday",
  sale_ending_cart: "Sale ending, in cart",
  sale_ending_asked: "Sale ending, asked",
  coupon_unused: "Code ending, not used",
  next_visit_due: "Next visit tomorrow",
};
const TRIGGER_GROUP: Record<JourneyTrigger, string> = {
  booking_came: "Bookings", booking_no_show: "Bookings", booking_paid: "Bookings", next_visit_due: "Bookings",
  order_paid: "Orders", order_delivered: "Orders", order_date_moved: "Orders",
  item_asked: "Shopping", cart_left: "Shopping", birthday: "Dates",
  sale_ending_cart: "Offers", sale_ending_asked: "Offers", coupon_unused: "Offers",
};
/** The start picker, grouped. */
export const TRIGGER_OPTIONS = (Object.keys(TRIGGER_LABELS) as JourneyTrigger[])
  .map((k) => ({ value: k, label: TRIGGER_LABELS[k], group: TRIGGER_GROUP[k] }));
/** Only these starts have a service ("only for some services"). */
export const BOOKING_TRIGGERS: ReadonlySet<JourneyTrigger> = new Set<JourneyTrigger>(["booking_came", "booking_no_show", "booking_paid", "next_visit_due"]);
/** Only these starts have hours before the offer ends (services/journeys.py OFFER_TRIGGERS). */
export const OFFER_TRIGGERS: ReadonlySet<JourneyTrigger> = new Set<JourneyTrigger>(["sale_ending_cart", "sale_ending_asked", "coupon_unused"]);
const ORDER_STOP_DEFAULT: ReadonlySet<JourneyTrigger> = new Set<JourneyTrigger>(["order_paid", "order_delivered", "item_asked", "cart_left",
  ...Array.from(OFFER_TRIGGERS)]);

/** Service messages: never held by the daily limit or by another journey (services/journey_runs.py SERVICE_TRIGGERS). */
const SERVICE_TRIGGERS: ReadonlySet<JourneyTrigger> = new Set<JourneyTrigger>(["order_date_moved", "booking_paid", "next_visit_due"]);

export const PRIORITY_OPTIONS: { value: JourneyPriority; label: string }[] = [
  { value: "high", label: "High" }, { value: "normal", label: "Normal" }, { value: "low", label: "Low" },
];

/** The one line under the priority picker. */
export function priorityHint(trigger: JourneyTrigger): string {
  return SERVICE_TRIGGERS.has(trigger)
    ? "This journey tells customers about their own order or booking, so it always goes and never waits for another journey."
    : "A customer gets one journey message a day. If two are due together, the higher priority goes and the other waits for the next day. A birthday wish always goes on the birthday.";
}

/** A step's "may wait" tick: service messages wait only for message hours. */
export function waitLabel(trigger: JourneyTrigger): string {
  return SERVICE_TRIGGERS.has(trigger) ? "May wait for message hours" : "May wait for message hours and the daily limit";
}

/** The list's badge: High and Low only. */
export function priorityBadge(p: JourneyPriority | undefined): string | null {
  return p === "high" ? "High priority" : p === "low" ? "Low priority" : null;
}

/** The run's own details a step can use, per start: what services/journey_starts.py puts in each run's context. */
export type DetailField = { key: string; label: string };
const ORDER: DetailField[] = [{ key: "order_number", label: "Order number" }];
const SERVICE: DetailField[] = [{ key: "service", label: "Service" }];
const SALE: DetailField[] = [{ key: "item", label: "Item" }, { key: "sale_price", label: "Sale price" }, { key: "ends", label: "Ends on" }];
export const DETAIL_FIELDS: Record<JourneyTrigger, DetailField[]> = {
  booking_came: SERVICE,
  booking_no_show: SERVICE,
  booking_paid: [...SERVICE, { key: "when", label: "Date and time" }],
  order_paid: [...ORDER, { key: "amount", label: "Amount" }],
  order_delivered: ORDER,
  order_date_moved: [...ORDER, { key: "new_date", label: "New date" }],
  item_asked: [{ key: "item", label: "Item" }, { key: "price", label: "Price" }],
  cart_left: [{ key: "cart_link", label: "Cart link" }, { key: "items", label: "Number of items" }],
  birthday: [],
  sale_ending_cart: [...SALE, { key: "cart_link", label: "Cart link" }],
  sale_ending_asked: SALE,
  next_visit_due: [...SERVICE, { key: "next_date", label: "Next visit date" }],
  coupon_unused: [{ key: "code", label: "Coupon code" }, { key: "offer_link", label: "Offer link" }, { key: "ends", label: "Ends on" }],
};

const UNIT_MINUTES: Record<WaitUnit, number> = { minutes: 1, hours: 60, days: 1440 };

export interface DraftStep {
  wait: string;
  unit: WaitUnit;
  kind: "text" | "template" | "call";
  text: string;
  /** Call step: what the caller should do. */
  note: string;
  /** Template step: what fills each blank ({{1}}, {{2}}...): "name" or a detail key. Empty = the usual rule. */
  vars: string[];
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
  /** Offer starts: how many hours before the sale or code ends. */
  hoursBefore: string;
  stopReply: boolean;
  stopBooked: boolean;
  stopOrdered: boolean;
  enabled: boolean;
  priority: JourneyPriority;
  steps: DraftStep[];
}

/** A wait is a whole number of units, from 0 minutes to 400 days. Null = not valid yet. */
export function waitToMinutes(wait: string, unit: WaitUnit): number | null {
  if (!/^\d+$/.test(wait.trim())) return null;
  const minutes = Number(wait) * UNIT_MINUTES[unit];
  return minutes <= MAX_WAIT_MINUTES ? minutes : null;
}

export function newStep(): DraftStep {
  return { wait: "1", unit: "days", kind: "text", text: "", note: "", vars: [], template: "", backup: "", canWait: true,
    skipOn: false, skipTemplate: "", skipHours: "24" };
}

export function newDraft(seed: Partial<JourneyDraft> = {}): JourneyDraft {
  return { name: "", trigger: "booking_came", services: [], hoursBefore: "24", stopReply: false, stopBooked: true, stopOrdered: false,
    enabled: false, priority: "normal", steps: [newStep()], ...seed };
}

/** What can fill a blank or a {key} for this start: the customer's name and the start's details. */
function fillKeys(trigger: JourneyTrigger): Set<string> {
  return new Set(["name", ...DETAIL_FIELDS[trigger].map((f) => f.key)]);
}

/** What fills each of a template's blanks unless picked: the name, then the start's details in order.
 *  Never empty: Meta refuses a template sent with an empty value. */
export function defaultFill(blanks: number, details: DetailField[]): string[] {
  return Array.from({ length: blanks }, (_, k) => (k === 0 ? "name" : details[k - 1]?.key ?? "name"));
}

/** A new start: its own "stop when they order" default, services only where a service exists, and picked
 *  template blanks dropped when the new start can't fill them. */
export function withTrigger(d: JourneyDraft, trigger: JourneyTrigger): JourneyDraft {
  const keys = fillKeys(trigger);
  return { ...d, trigger, stopOrdered: ORDER_STOP_DEFAULT.has(trigger),
    services: BOOKING_TRIGGERS.has(trigger) ? d.services : [],
    hoursBefore: d.hoursBefore || "24",
    steps: d.steps.map((s, i) => {
      const kept = s.vars.every((v) => keys.has(v)) ? s : { ...s, vars: [] };
      if (i !== 0) return kept;
      // A blank first step's "wait 1 day" would come due as the offer ends (24 hours before): it goes out at once
      // instead, and switching back puts the day back. A step someone has worked on is never changed.
      if (OFFER_TRIGGERS.has(trigger) && sameStep(kept, newStep())) return { ...OFFER_FIRST_STEP };
      if (!OFFER_TRIGGERS.has(trigger) && sameStep(kept, OFFER_FIRST_STEP)) return newStep();
      return kept;
    }) };
}

const OFFER_FIRST_STEP: DraftStep = { ...newStep(), wait: "0", unit: "minutes" };
const sameStep = (a: DraftStep, b: DraftStep) => JSON.stringify(a) === JSON.stringify(b);

function stepFrom(s: JourneyStep): DraftStep {
  const { wait, unit } = s.delay_minutes === 0 ? { wait: "0", unit: "minutes" as WaitUnit } : splitMinutes(s.delay_minutes);
  return {
    wait, unit,
    kind: s.message_type,
    text: s.message_content ?? "",
    note: s.note ?? "",
    vars: s.message_type === "template" ? s.template_variables ?? [] : [],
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
    hoursBefore: String(j.trigger_filter?.hours_before ?? 24),
    stopReply: j.stop_on_reply,
    stopBooked: j.stop_on_booked,
    stopOrdered: Boolean(j.stop_on_ordered),
    enabled: j.enabled,
    priority: j.priority ?? "normal",
    steps: (j.steps ?? []).map(stepFrom),
  };
}

/** `varsFor(template)`: the values for that template's placeholders (same rule as Lead Reply follow-ups). */
export function draftToBody(d: JourneyDraft, varsFor: (templateName: string) => string[]): JourneyBody {
  return {
    name: d.name.trim(),
    trigger: d.trigger,
    trigger_filter: OFFER_TRIGGERS.has(d.trigger) ? { hours_before: Number(d.hoursBefore) }
      : d.services.length && BOOKING_TRIGGERS.has(d.trigger) ? { service_ids: d.services } : {},
    stop_on_reply: d.stopReply,
    stop_on_booked: d.stopBooked,
    stop_on_ordered: d.stopOrdered,
    enabled: d.enabled,
    priority: d.priority,
    steps: d.steps.map((s) => {
      const delay_minutes = waitToMinutes(s.wait, s.unit) ?? 0;
      if (s.kind === "call") {
        return { delay_minutes, message_type: "call" as const, message_content: null, template_name: null,
          template_variables: null, fallback_template_name: null, fallback_template_variables: null,
          can_wait: false, skip_if_sent: null, note: s.note.trim() };
      }
      const text = s.kind === "text";
      return {
        delay_minutes,
        message_type: s.kind,
        message_content: text ? s.text.trim() : null,
        template_name: text ? null : s.template || null,
        template_variables: text ? null : s.template ? (s.vars.length ? s.vars : varsFor(s.template)) : null,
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
  if (OFFER_TRIGGERS.has(d.trigger)) {
    const h = /^\d+$/.test(d.hoursBefore.trim()) ? Number(d.hoursBefore) : 0;
    if (h < 1 || h > MAX_HOURS_BEFORE) return { step: null, message: `Pick 1 to ${MAX_HOURS_BEFORE} hours before the end` };
  }
  if (!d.steps.length) return { step: null, message: "Add at least one step" };
  if (d.steps.length > MAX_STEPS) return { step: null, message: `A journey can have up to ${MAX_STEPS} steps` };
  for (let i = 0; i < d.steps.length; i++) {
    const s = d.steps[i];
    const n = i + 1;
    const bad = (message: string) => ({ step: n, message });
    if (waitToMinutes(s.wait, s.unit) === null) return bad(`Step ${n}: each wait must be from 0 minutes to 400 days`);
    if (s.kind === "call") {
      if (s.note.trim().length > MAX_NOTE) return bad(`Step ${n}: keep the call note under ${MAX_NOTE} characters`);
      continue;
    }
    if (s.kind === "template") {
      if (!s.template) return bad(`Step ${n}: pick an approved template`);
    } else {
      const text = s.text.trim();
      if (!text) return bad(`Step ${n} needs a message`);
      const unknown = Array.from(text.matchAll(/\{([a-z_]+)\}/g)).find((m) => !fillKeys(d.trigger).has(m[1]));
      if (unknown) return bad(`Step ${n}: {${unknown[1]}} isn't a detail this start has`);
      if (text.length > MAX_TEXT) return bad(`Step ${n}: keep the message under ${MAX_TEXT} characters`);
      if (!s.backup) return bad(`Step ${n}: add a backup template for customers who haven't written in 24 hours`);
    }
    if (s.skipOn) {
      if (!s.skipTemplate) return bad(`Step ${n}: pick the template that makes this step skip`);
      const h = /^\d+$/.test(s.skipHours.trim()) ? Number(s.skipHours) : 0;
      if (h < 1 || h > MAX_SKIP_HOURS) return bad(`Step ${n}: the skip window is from 1 to ${MAX_SKIP_HOURS} hours`);
    }
  }
  if (OFFER_TRIGGERS.has(d.trigger)) {
    // Waits add up from the start; a step due at the end is stopped and never sends.
    let due = 0;
    for (let i = 0; i < d.steps.length; i++) {
      due += waitToMinutes(d.steps[i].wait, d.steps[i].unit) ?? 0;
      if (due >= Number(d.hoursBefore) * 60) return { step: i + 1,
        message: `Step ${i + 1}: it would go out after the offer ends (it starts ${Number(d.hoursBefore)} hours before). Shorten the waits` };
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
      stopBooked: false,   // booking the next visit at the counter must not cancel it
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
  {
    key: "cart_left",
    title: "Abandoned cart",
    summary: "Items left in the cart for an hour → send the cart link. Stops when they order.",
    build: () => withTrigger(newDraft({
      name: "Abandoned cart",
      steps: [{ ...newStep(), wait: "0", unit: "minutes", kind: "text",
        text: "Hi {name}, you left {items} items in your cart. You can finish your order here: {cart_link}" }],
    }), "cart_left"),
  },
  {
    key: "item_asked",
    title: "Asked about an item, didn't buy",
    summary: "Asks about an item → wait 2 days → send a template. Stops when they order.",
    build: () => withTrigger(newDraft({
      name: "Asked about an item",
      steps: [{ ...newStep(), wait: "2", unit: "days", kind: "template" }],
    }), "item_asked"),
  },
  {
    key: "birthday",
    title: "Birthday wish",
    summary: "From 10 AM on their birthday → send a template. Birthday comes from the customer's details.",
    build: () => withTrigger(newDraft({
      name: "Birthday wish",
      steps: [{ ...newStep(), wait: "0", unit: "minutes", kind: "template" }],
    }), "birthday"),
  },
  {
    key: "reorder",
    title: "Reorder reminder",
    summary: "Order delivered → wait 30 days → send a template to order again. Stops when they order.",
    build: () => withTrigger(newDraft({
      name: "Reorder reminder",
      steps: [{ ...newStep(), wait: "30", unit: "days", kind: "template" }],
    }), "order_delivered"),
  },
  {
    key: "next_visit",
    title: "Next visit reminder",
    summary: "The day before the next visit's date, from 10 AM → send a template. Save the date after marking Came.",
    build: () => newDraft({
      name: "Next visit reminder",
      trigger: "next_visit_due",
      steps: [{ ...newStep(), wait: "0", unit: "minutes", kind: "template" }],
    }),
  },
  {
    key: "aftercare",
    title: "Aftercare tips",
    summary: "Marked Came → wait 3 hours → send your tips. Change the text to your own advice.",
    build: () => newDraft({
      name: "Aftercare tips",
      trigger: "booking_came",
      stopBooked: false,   // booking the next visit at the counter must not cancel it
      steps: [{ ...newStep(), wait: "3", unit: "hours", kind: "text",
        text: "Hi {name}, thank you for visiting us. Please follow the care tips our team shared with you. If you have any questions, reply here and we will help." }],
    }),
  },
  {
    key: "recall",
    title: "6-month recall",
    summary: "Marked Came → wait 180 days → send a template to come again. Stops when they book.",
    build: () => newDraft({
      name: "6-month recall",
      trigger: "booking_came",
      steps: [{ ...newStep(), wait: "180", unit: "days", kind: "template" }],
    }),
  },
  {
    key: "exchange",
    title: "Exchange window",
    summary: "Order delivered → wait 5 days → send a template. Suits a 7-day exchange window; change the days to match yours.",
    build: () => ({
      ...withTrigger(newDraft({
        name: "Exchange window",
        stopBooked: false,
        steps: [{ ...newStep(), wait: "5", unit: "days", kind: "template" }],
      }), "order_delivered"),
      stopOrdered: false,   // a new order must not cancel the reminder about this one
    }),
  },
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
  if (h.status === "waiting" && h.reason?.startsWith("Waiting")) return `Step ${h.step_index + 1}: ${h.reason}`;
  return [`Step ${h.step_index + 1}: ${HISTORY_STATUS[h.status]?.label ?? h.status}`, h.what, h.reason].filter(Boolean).join(" · ");
}

/** Why the step a customer is held at has not gone yet; null when nothing holds it. */
export function waitingReason(r: Pick<JourneyRun, "status" | "next_index" | "history">): string | null {
  if (r.status !== "running") return null;
  return r.history.find((h) => h.step_index === (r.next_index ?? 0) && h.status === "waiting")?.reason ?? null;
}
