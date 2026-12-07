import { apiFetch } from "@/lib/api";

/**
 * Call IQ reports: Live, Evaluation, Results (v9.2 #21). Every call is /api/v1/call-iq/...
 * Readers are defensive: a key the server leaves out is simply not shown (revenue_paise is left out
 * for people without deals.view, and the screens then hide the money column).
 */

// ─── Live ─────────────────────────────────────────────────────────────────────

export type LiveState = "on_call" | "on_break" | "idle" | "off";

export interface LivePerson {
  caller_id: string;
  name: string;
  state: LiveState;
  since: string | null;
  calls_today: number;
  break_minutes_today: number;
  /** Today's calls this person marked Connected. */
  connected?: number;
  talk_seconds?: number;
  /** How their latest call today went out: cloud (telecmi) or own SIM (sim_basic). Null with no call today. */
  provider?: "telecmi" | "sim_basic" | null;
  /** The lead on the call right now: name only, never the number. */
  on_call_lead?: { lead_id: string; name: string | null } | null;
  /** Leads still being worked that this person holds. */
  open_leads?: number;
}

/** A scheduled call due from 30 minutes ago to 15 minutes from now, not done yet. */
export interface LiveCallback {
  job_id: string;
  lead_id: string;
  name: string | null;
  /** Masked (98•••••210) for a telecaller when the business hides numbers. */
  phone: string;
  caller_id: string;
  caller_name: string | null;
  due_at: string;
  why: string | null;
  /** The time has already passed. */
  late?: boolean;
}

/** A Hot lead nobody has called yet today. */
export interface LiveWaitingLead {
  lead_id: string;
  name: string | null;
  phone: string;
  caller_id: string;
  caller_name: string | null;
}

/** "Connected" is safe above this share of today's calls (the server's CONNECT_SAFE_PCT). */
export const CONNECT_SAFE_PCT = 40;

export interface LiveStats {
  calls_today: number;
  calls_yesterday: number;
  connected: number;
  connected_pct: number;
  interested: number;
  visits_today: number;
  callbacks_due: number;
  callbacks_late: number;
  hot_waiting: number;
  oldest_wait_minutes: number | null;
}

/** Someone not logged in today while open leads wait with them. */
export interface LiveIdlePerson {
  caller_id: string;
  name: string;
  open_leads: number;
  /** When their status last changed (left out by an older server). */
  since?: string | null;
}

export interface LiveResponse {
  callers: LivePerson[];
  as_of?: string;
  callbacks_due?: LiveCallback[];
  waiting?: { total: number; rows: LiveWaitingLead[]; oldest_wait_minutes?: number | null };
  stats?: LiveStats;
  idle_with_leads?: LiveIdlePerson[];
}

export interface MoveLeadsResult {
  moved: number;
  to: { name: string; count: number }[];
  /** Nobody could take the leads (the chosen person is on leave, or nobody else is free): nothing moved. */
  no_one_free: boolean;
  /** More than 10,000 leads: only the first 10,000 moved. */
  capped?: boolean;
  /** Give a list only: leads left where they are because their holder can already take them. */
  kept?: number;
}

/** Hand one person's open leads to `to` (a caller id) or share them evenly (null). Needs team.manage. */
export function moveLeads(fromCallerId: string, toCallerId: string | null): Promise<MoveLeadsResult> {
  return apiFetch<MoveLeadsResult>("/api/v1/call-iq/move-leads", {
    method: "POST",
    body: JSON.stringify({ from_caller_id: fromCallerId, to_caller_id: toCallerId }),
  });
}

export function canMoveLeads(role: string | null, permissions: string[]): boolean {
  return role === "owner" || permissions.includes("team.manage");
}

// ─── Leads to call ────────────────────────────────────────────────────────────

export interface CallListRow {
  lead_id: string;
  name: string | null;
  /** Masked (98•••••210) for a telecaller when the business hides numbers. */
  phone: string;
  caller_id: string | null;
  caller_name: string | null;
  /** The language of their latest call that named one, else "Any". */
  language: string;
  waiting_since: string | null;
}

export interface CallList {
  key: string;
  label: string;
  kind: "fills_itself" | "upload";
  count: number;
  given_to: { caller_id: string; name: string; count: number }[];
  /** Leads on the list that nobody holds yet. */
  unassigned: number;
  /** The first 20, longest waiting first. */
  rows: CallListRow[];
}

export interface LeadsToCallResponse {
  lists: CallList[];
  as_of?: string;
}

export function getLeadLists(): Promise<LeadsToCallResponse> {
  return apiFetch<LeadsToCallResponse>("/api/v1/call-iq/lists");
}

/** Give a whole list to `to` (a caller id) or share it evenly (null). Needs team.manage. */
export function giveList(key: string, toCallerId: string | null): Promise<MoveLeadsResult> {
  return apiFetch<MoveLeadsResult>(`/api/v1/call-iq/lists/${encodeURIComponent(key)}/give`, {
    method: "POST",
    body: JSON.stringify({ to_caller_id: toCallerId }),
  });
}

/** "due in 10 min" / "due now" / "20 min late", from the minutes between now and the scheduled time. */
export function dueText(dueAt: string, now: Date = new Date()): string {
  const due = new Date(dueAt);
  if (Number.isNaN(due.getTime())) return "";
  const mins = Math.round((due.getTime() - now.getTime()) / 60_000);
  if (mins === 0) return "due now";
  return mins > 0 ? `due in ${minutesText(mins)}` : `${minutesText(-mins)} late`;
}

export const LIVE_REFRESH_MS = 20_000;

export function getLive(): Promise<LiveResponse> {
  return apiFetch<LiveResponse>("/api/v1/call-iq/live");
}

const STATE_LABELS: Record<LiveState, string> = {
  on_call: "On a call",
  on_break: "On a break",
  idle: "Free",
  off: "Not logged in",
};

export function stateLabel(state: string): string {
  return STATE_LABELS[state as LiveState] ?? "Not logged in";
}

const STATE_ORDER: Record<LiveState, number> = { on_call: 0, idle: 1, on_break: 2, off: 3 };

/** On a call first, then free, then on a break, then not logged in; names A to Z inside each group. */
export function sortLive(people: LivePerson[]): LivePerson[] {
  return [...people].sort(
    (a, b) => (STATE_ORDER[a.state] ?? 9) - (STATE_ORDER[b.state] ?? 9) || a.name.localeCompare(b.name),
  );
}

export function countByState(people: LivePerson[]): Record<LiveState, number> {
  const out: Record<LiveState, number> = { on_call: 0, on_break: 0, idle: 0, off: 0 };
  for (const p of people) out[(p.state in out ? p.state : "off") as LiveState] += 1;
  return out;
}

export function minutesText(minutes: number | null | undefined): string {
  if (minutes === null || minutes === undefined || Number.isNaN(minutes)) return "—";
  const m = Math.max(0, Math.round(minutes));
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60);
  const r = m % 60;
  return r ? `${h}h ${r}m` : `${h}h`;
}

/** "for 12 min" while on a call or break, "since 10:02 AM" for free / not logged in. "" when unknown. */
export function sinceText(person: Pick<LivePerson, "state" | "since">, now: Date = new Date()): string {
  if (!person.since) return "";
  const at = new Date(person.since);
  if (Number.isNaN(at.getTime())) return "";
  if (person.state === "on_call" || person.state === "on_break") {
    return `for ${minutesText((now.getTime() - at.getTime()) / 60_000)}`;
  }
  const clock = new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", hour: "numeric", minute: "2-digit", hour12: true }).format(at);
  const day = (d: Date) => new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(d);
  if (day(at) === day(now)) return `since ${clock.toUpperCase()}`;
  const date = new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short" }).format(at);
  return `since ${date}, ${clock.toUpperCase()}`;
}

// ─── Evaluation ───────────────────────────────────────────────────────────────

export type EvaluationPeriod = "7d" | "30d";

export interface EvaluationPerson {
  caller_id: string;
  name: string;
  calls_scored: number;
  avg_score: number | null;
  best: number | null;
  worst: number | null;
  top_weak_points: string[];
}

export interface LowestCall {
  call_log_id: string;
  caller_id: string;
  caller_name: string | null;
  score: number;
  at: string | null;
  lead_id: string | null;
  lead_name: string | null;
}

export interface EvaluationResponse {
  period: EvaluationPeriod;
  available: boolean;
  message?: string;
  callers: EvaluationPerson[];
  lowest_calls: LowestCall[];
}

export const EVALUATION_PERIODS: { value: EvaluationPeriod; label: string }[] = [
  { value: "7d", label: "Last 7 days" },
  { value: "30d", label: "Last 30 days" },
];

export function getEvaluation(period: EvaluationPeriod): Promise<EvaluationResponse> {
  return apiFetch<EvaluationResponse>(`/api/v1/call-iq/evaluation?period=${period}`);
}

export type ScoreTone = "good" | "ok" | "low" | "none";

/** 75 and up is good, 50 to 74 is okay, below 50 needs help. */
export function scoreTone(score: number | null | undefined): ScoreTone {
  if (score === null || score === undefined || Number.isNaN(score)) return "none";
  if (score >= 75) return "good";
  if (score >= 50) return "ok";
  return "low";
}

export function scoreText(score: number | null | undefined): string {
  if (score === null || score === undefined || Number.isNaN(score)) return "—";
  return Number.isInteger(score) ? String(score) : score.toFixed(1);
}

/** The call review page for one call. */
export function callReviewHref(callLogId: string): string {
  return `/dashboard/call-reviews?call=${encodeURIComponent(callLogId)}`;
}

// ─── Results ──────────────────────────────────────────────────────────────────

export type ResultsPeriod = "today" | "7d" | "30d" | "month";

export interface ResultsRow {
  calls: number;
  connected: number;
  /** Seconds on the phone (each call's recorded length). Left out by an older server. */
  talk_seconds?: number;
  /** Visits booked by phone. Left out by an older server. */
  visits?: number;
  /** Calls whose result was one of the two "interested" ones. Left out by an older server. */
  interested?: number;
  orders: number;
  revenue_paise?: number;
}

/** The same totals for the days before (yesterday, the 7 days before, ... or last month up to the same day). */
export interface ResultsPrevious {
  calls: number;
  connected: number;
  visits: number;
  orders: number;
  interested: number;
  revenue_paise?: number;
}

export interface ResultsPerson extends ResultsRow { caller_id: string; name: string }

export interface ResultsResponse {
  period: ResultsPeriod;
  callers: ResultsPerson[];
  totals: ResultsRow;
  /** Left out by an older server. */
  previous?: ResultsPrevious;
  /** Scheduled calls that fell due in the days, and how many of them were late. null = the lookup failed
   * (show "Couldn't load", never "None due"); left out by an older server. */
  callbacks?: { late: number; total: number } | null;
}

export const RESULTS_PERIODS: { value: ResultsPeriod; label: string }[] = [
  { value: "today", label: "Today" },
  { value: "7d", label: "Last 7 days" },
  { value: "30d", label: "Last 30 days" },
  { value: "month", label: "This month" },
];

export function getResults(period: ResultsPeriod): Promise<ResultsResponse> {
  return apiFetch<ResultsResponse>(`/api/v1/call-iq/results?period=${period}`);
}

/** The money column is shown only when the server sent money. */
export function showsMoney(data: ResultsResponse | null | undefined): boolean {
  return !!data && typeof data.totals?.revenue_paise === "number";
}

/** "3 of 4 picked up", or "No calls". */
export function pickedUpText(row: Pick<ResultsRow, "calls" | "connected">): string {
  if (!row.calls) return "No calls";
  return `${row.connected} of ${row.calls} picked up`;
}

/** "1 h 5 min", "12 min", "40 s", or "0 min". */
export function talkText(seconds: number | undefined): string {
  const s = Math.max(0, Math.round(seconds ?? 0));
  if (s === 0) return "0 min";
  if (s < 60) return `${s} s`;
  const mins = Math.round(s / 60);
  if (mins < 60) return `${mins} min`;
  return `${Math.floor(mins / 60)} h ${mins % 60} min`;
}

export type ResultsSortKey = "name" | "calls" | "connected" | "connect_pct" | "interested" | "talk_seconds" | "visits" | "orders" | "revenue_paise";

/** The per-person rows sorted by one column; ties fall back to the name. Names sort A to Z when going up. */
export function sortResults(rows: ResultsPerson[], key: ResultsSortKey, dir: "asc" | "desc"): ResultsPerson[] {
  const sign = dir === "asc" ? 1 : -1;
  return [...rows].sort((a, b) => {
    const byName = a.name.localeCompare(b.name);
    if (key === "name") return sign * byName;
    const value = (r: ResultsPerson) => (key === "connect_pct" ? (r.calls ? r.connected / r.calls : 0) : (r[key as Exclude<ResultsSortKey, "name" | "connect_pct">] ?? 0));
    const diff = value(a) - value(b);
    return diff !== 0 ? sign * diff : byName;
  });
}

/** The India-time dates a period covers, as YYYY-MM-DD, the same days the server counts. */
export function periodDates(period: ResultsPeriod, todayIso: string): { from: string; to: string } {
  if (period === "month") return { from: `${todayIso.slice(0, 8)}01`, to: todayIso };
  const days = period === "today" ? 1 : period === "7d" ? 7 : 30;
  const d = new Date(`${todayIso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() - (days - 1));
  return { from: d.toISOString().slice(0, 10), to: todayIso };
}

// ─── Who may open which screen ────────────────────────────────────────────────

/** Same rule as the server: the owner passes; a .manage permission also counts as .view. */
export function hasView(role: string | null, permissions: string[], permission: string): boolean {
  if (role === "owner") return true;
  if (permissions.includes(permission)) return true;
  return permission.endsWith(".view") && permissions.includes(`${permission.slice(0, -5)}.manage`);
}

export function canOpenLive(role: string | null, permissions: string[]): boolean {
  return hasView(role, permissions, "team.view") || hasView(role, permissions, "telecalling.view");
}

/** Bulk Calls has its own Roles switch (bulk_calls.view; bulk_calls.manage implies it), same as the API. */
export function canOpenBulkCalls(role: string | null, permissions: string[]): boolean {
  return hasView(role, permissions, "bulk_calls.view");
}

/** Starting, stopping and changing campaigns needs bulk_calls.manage, same as the API. */
export function canManageBulkCalls(role: string | null, permissions: string[]): boolean {
  return hasView(role, permissions, "bulk_calls.manage");
}

/** Interested (people who pressed 1): Bulk Calls access, or any telecaller with the Dialer. Same rule as the API. */
export function canOpenInterested(role: string | null, permissions: string[]): boolean {
  return hasView(role, permissions, "bulk_calls.view") || permissions.includes("telecalling.dialer");
}

export function canOpenTeamReports(role: string | null, permissions: string[]): boolean {
  return hasView(role, permissions, "team.view");
}

/** The call charts and the download read the Reports numbers: owner, Reports access (analytics.view), or a Team leader. */
export function canSeeCallCharts(role: string | null, permissions: string[], roleSlug: string | null): boolean {
  return role === "owner" || permissions.includes("analytics.view") || roleSlug === "team_leader";
}

/** The download also needs the right to take customer lists out (leads.download), and the server wants analytics.view. */
export function canDownloadCalls(role: string | null, permissions: string[]): boolean {
  return role === "owner" || (permissions.includes("analytics.view") && permissions.includes("leads.download"));
}
