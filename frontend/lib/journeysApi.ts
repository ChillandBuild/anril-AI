import { apiFetch } from "@/lib/api";

/** Journeys (docs/plans/journeys-page-step-2.md). Backend: routes/journeys.py. */

const BASE = "/api/v1/journeys";

/** services/journeys.py TRIGGERS. The newer ones (migration 410) start from services/journey_starts.py. */
export type JourneyTrigger =
  | "booking_came" | "booking_no_show" | "booking_paid" | "next_visit_due"
  | "order_paid" | "order_delivered" | "order_date_moved"
  | "item_asked" | "cart_left" | "birthday"
  | "sale_ending_cart" | "sale_ending_asked" | "coupon_unused";

/** Who goes first when two journeys are due for the same customer on the same day. */
export type JourneyPriority = "high" | "normal" | "low";

export type JourneyStep = {
  delay_minutes: number;
  /** call: the customer goes to Calling › Leads to call, with `note`. */
  message_type: "text" | "template" | "call";
  message_content: string | null;
  template_name: string | null;
  template_variables: string[] | null;
  fallback_template_name: string | null;
  fallback_template_variables: string[] | null;
  /** false = goes out on time: never held by message hours or the daily limit (one journey message a day still holds it). */
  can_wait: boolean;
  /** Skip this step when that template reached the customer in the last `hours`. */
  skip_if_sent: { template_name: string; hours: number } | null;
  note?: string | null;
};

export type JourneyBody = {
  name: string;
  trigger: JourneyTrigger;
  /** service_ids: booking starts only; hours_before: offer starts only (1-168). */
  trigger_filter: { service_ids?: string[]; hours_before?: number };
  steps: JourneyStep[];
  stop_on_reply: boolean;
  stop_on_booked: boolean;
  /** Stop when they place another order (default on for order, item and cart starts). */
  stop_on_ordered: boolean;
  enabled: boolean;
  priority: JourneyPriority;
};

export type Journey = JourneyBody & {
  id: string;
  version: number;
  in_it_now?: number;
  created_at?: string;
  updated_at?: string;
};

export type JourneyHistoryRow = {
  run_id: string;
  step_index: number;
  status: "sent" | "sent_fallback" | "failed" | "skipped" | "waiting";
  reason_code: string | null;
  reason: string | null;
  what: string | null;
  created_at: string;
};

export type JourneyRun = {
  id: string;
  lead_id: string | null;
  lead_name: string | null;
  test: boolean;
  status: "running" | "finished" | "stopped";
  stop_reason: string | null;
  stop_words: string | null;
  next_index: number | null;
  next_at: string | null;
  hold_until: string | null;
  journey_version: number | null;
  started_at: string | null;
  history: JourneyHistoryRow[];
};

export type JourneyReportStep = {
  index: number | null;
  what: string;
  sent: number;
  sent_fallback: number;
  failed: number;
  skipped: number;
};

export type JourneyReport = {
  started: number;
  running: number;
  finished: number;
  stopped: number;
  steps: JourneyReportStep[];
  held_now: { code: string; words: string; n: number }[];
  stopped_why: { code: string; words: string; n: number }[];
};

export type LeadJourney = {
  run_id: string;
  journey_id: string;
  journey_name: string | null;
  status: "running" | "finished" | "stopped";
  step: number;
  steps: number;
  next_at: string | null;
  hold_until: string | null;
  stop_words: string | null;
  finished_at: string | null;
};

export type JourneySettings = { daily_cap: number; max_cap: number };
export type JourneyService = { id: string; name: string; active: boolean };

const json = (method: string, body?: unknown): RequestInit => ({
  method,
  ...(body === undefined ? {} : { body: JSON.stringify(body) }),
});
const id = (v: string) => encodeURIComponent(v);

export const journeysApi = {
  list: () => apiFetch<{ data: Journey[] }>(BASE).then((r) => r.data ?? []),
  /** Booking services for the "only for some services" picker (read-only, needs no bookings access). */
  services: () => apiFetch<{ data: JourneyService[] }>(`${BASE}/services`).then((r) => r.data ?? []),
  settings: () => apiFetch<JourneySettings>(`${BASE}/settings`),
  saveSettings: (dailyCap: number) => apiFetch<JourneySettings>(`${BASE}/settings`, json("PUT", { daily_cap: dailyCap })),
  create: (body: JourneyBody) => apiFetch<Journey>(BASE, json("POST", body)),
  update: (journeyId: string, body: JourneyBody) => apiFetch<Journey>(`${BASE}/${id(journeyId)}`, json("PATCH", body)),
  remove: (journeyId: string) => apiFetch<{ ok: boolean }>(`${BASE}/${id(journeyId)}`, json("DELETE")),
  setEnabled: (journeyId: string, on: boolean) => apiFetch<Journey>(`${BASE}/${id(journeyId)}/enabled`, json("POST", { on })),
  runs: (journeyId: string) => apiFetch<{ data: JourneyRun[] }>(`${BASE}/${id(journeyId)}/runs`).then((r) => r.data ?? []),
  report: (journeyId: string) => apiFetch<JourneyReport>(`${BASE}/${id(journeyId)}/report`),
  test: (journeyId: string, phone: string) =>
    apiFetch<{ run_id: string | null; status: string }>(`${BASE}/${id(journeyId)}/test`, json("POST", { phone })),
  stopRun: (runId: string) => apiFetch<{ ok: boolean }>(`${BASE}/runs/${id(runId)}/stop`, json("POST")),
  forLead: (leadId: string) => apiFetch<{ data: LeadJourney[] }>(`${BASE}/for-lead/${id(leadId)}`).then((r) => r.data ?? []),
};
