import { API_URL, getAuthHeaders } from "@/lib/api";
import type { CallAgainGroup } from "@/lib/bulkCallsActions";
import type { AiHandover, AiMeter, AiSettings, VoiceAiConfig } from "@/lib/voiceCampaignsAi";

/* Bulk Calls (voice campaigns): typed calls to /api/v1/voice-campaigns. */

const BASE = `${API_URL}/api/v1/voice-campaigns`;

export type VoiceConfig = {
  enabled: boolean;
  caller_id: string | null;
  at_a_time: number;
  calling_hours: string;
  /** Missing on an older backend: read it through telecallersOf(). */
  telecallers?: Partial<VoiceTelecallers>;
  /** This month's use. Missing on an older backend. */
  usage?: Partial<VoiceUsage>;
  /** True when calls are held back on Anril's side. Missing on an older backend. */
  paused?: boolean;
  paused_reason?: string | null;
  /** Anril AI: switched on by the Anril team, the client's Gemini key, this month's use. Missing on an older backend. */
  ai?: VoiceAiConfig;
};

export type VoiceUsage = {
  answered_this_month: number;
  monthly_cap: number;
  rupees_this_month: number;
  in_flight: number;
};

/** Usage numbers with every missing field defaulted to zero. */
export function usageOf(config: VoiceConfig): VoiceUsage {
  const u = config.usage ?? {};
  return {
    answered_this_month: u.answered_this_month ?? 0,
    monthly_cap: u.monthly_cap ?? 0,
    rupees_this_month: u.rupees_this_month ?? 0,
    in_flight: u.in_flight ?? 0,
  };
}

/** What a press of 1 does: add to the call-back list, or ring a free telecaller right away. */
export type OnInterested = "callback" | "connect" | "ai";
/** Where pressed-1 people go on the call-back list: one shared list, or straight to a free telecaller. */
export type InterestedAssign = "shared" | "auto";

export type VoiceTelecallers = { with_mobile: number; free_now: number; free_names: string[] };

/** Telecaller numbers with every missing field defaulted. */
export function telecallersOf(config: VoiceConfig): VoiceTelecallers {
  const t = config.telecallers ?? {};
  return {
    with_mobile: t.with_mobile ?? 0,
    free_now: t.free_now ?? 0,
    free_names: Array.isArray(t.free_names) ? t.free_names : [],
  };
}

/** What a press of a key does on the call. Key 1 is always "interested" and is not in this map. */
export type VoiceKeyAction = "connect" | "callback" | "stop";
export type VoiceKeyActions = Record<string, VoiceKeyAction>;

/** A saved recording in the library (GET /voice-campaigns/recordings). */
export type VoiceRecording = {
  id: string;
  name: string;
  audio_url: string;
  audio_seconds: number | null;
  file_name: string;
  created_at: string;
  /** Plays first when someone calls the Bulk Calls number back (one per business). */
  callback_greeting: boolean;
  used_count: number;
};

export type VoiceAudio = { audio_url: string; audio_seconds: number | null; file_name: string };

/** A saved group as the Bulk Calls picker sees it: name and size only (GET /voice-campaigns/groups). */
export type VoiceGroup = { id: string; name: string; member_count: number };

/** Up to 5 extra CSV columns per person, keyed by the cleaned column name (see contactKey). */
export type VoiceContactValues = Record<string, string>;

export type VoiceContact = { phone: string; name?: string; values?: VoiceContactValues };

export type VoiceAudience = { group_id?: string; contacts?: VoiceContact[] };

/** Where a list came from, for the results page's "Added" filter. A label only. Ignored for a group. */
export type VoiceAudienceSource = { source?: "csv" | "paste"; source_name?: string };

/** One list of people that entered a campaign: the first list, or one "+ Add numbers" (migration 370). */
export type VoiceBatch = {
  id: string;
  created_at: string;
  source_kind: "first" | "group" | "csv" | "paste" | "again";
  source_name: string | null;
  added_count: number;
  counts: Pick<VoiceCounts, "interested" | "not_interested" | "no_answer" | "queued" | "dialing" | "cancelled">;
  cost_inr: number;
};

export type AddNumbersPreview = VoicePreview & { skipped_already: number };

export type AddNumbersResult = {
  id: string;
  status: VoiceStatus;
  added: number;
  skipped_already: number;
  skipped_do_not_call: number;
  skipped_invalid: number;
  batch_id: string;
  scheduled_for: string | null;
};

export type VoicePreview = {
  total: number;
  skipped_do_not_call: number;
  skipped_invalid: number;
  estimate_minutes: number;
};

export type VoiceDraft = {
  id: string;
  total_count: number;
  skipped_do_not_call: number;
  skipped_invalid: number;
  estimate_minutes: number;
};

export type VoiceStatus = "draft" | "scheduled" | "running" | "stopped" | "done";
export type VoiceResult = "interested" | "not_interested" | "no_answer";

export type VoiceCounts = {
  queued: number;
  dialing: number;
  interested: number;
  not_interested: number;
  no_answer: number;
  cancelled: number;
  /** Interested people who talked to a telecaller live (connect campaigns). Missing on an older backend. */
  talked_live?: number;
  connect_missed?: number;
};

export type CampaignSummary = {
  id: string;
  name: string;
  status: VoiceStatus;
  stop_reason: string | null;
  total_count: number;
  audio_seconds: number | null;
  caller_id: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  counts: VoiceCounts;
  /** Missing on an older backend: treat as "callback". */
  on_interested?: OnInterested;
  interested_assign?: InterestedAssign;
  /** Start time (ISO) of a scheduled campaign. Missing on an older backend. */
  scheduled_for?: string | null;
  recording_id?: string | null;
  key_actions?: VoiceKeyActions | null;
  /** Rupees spent on this campaign so far. */
  cost_inr?: number;
  /** "ai" when Anril AI starts the call. Missing on an older backend: treat as "recording". */
  mode?: "recording" | "ai";
  ai_settings?: AiSettings | null;
  /** Why a running campaign is not dialing anyone right now, or null. Missing on an older backend. */
  waiting?: CampaignWaiting | null;
};

export type WaitingReason = "after_hours" | "our_side" | "lines_busy";
export type CampaignWaiting = { reason: WaitingReason; resumes_at: string | null };

export type ConnectStatus = "ringing" | "answered" | "missed" | "none_free";

export type VoiceCall = {
  id: string;
  name: string | null;
  phone: string;
  status: string;
  result: VoiceResult | null;
  ended_at: string | null;
  connect_status?: ConnectStatus | null;
  connect_caller_name?: string | null;
  /** Where a live call is right now. Missing on an older backend. */
  live_status?: "ringing" | "answered" | "ended" | null;
  /** The key the person pressed, as the server sends it. */
  digits?: string | null;
  contact_values?: VoiceContactValues | null;
  /** "ai" when Anril AI talked to this person. */
  call_kind?: string | null;
  ai_reason?: string | null;
  ai_note?: string | null;
  ai_handover?: AiHandover | null;
  /** The list this person came in with. Missing on an older backend. */
  batch_id?: string | null;
  /** Why a call ended or was never made; "removed" = taken out of the queue by hand. */
  hangup_reason?: string | null;
};

export type CampaignDetail = {
  campaign: CampaignSummary;
  calls: VoiceCall[];
  total_calls: number;
  /** The AI numbers of an AI campaign; null for a plain recording one. */
  ai_meter?: AiMeter | null;
  /** The lists of people in this campaign, oldest first. Missing on an older backend: treat as []. */
  batches?: VoiceBatch[];
};

/** Shown whenever the server gives no usable reason. */
export const VOICE_GENERIC_ERROR = "Something went wrong. Please try again.";

async function readError(res: Response): Promise<string> {
  try {
    const body: unknown = await res.json();
    if (body && typeof body === "object" && "detail" in body) {
      const detail = (body as { detail: unknown }).detail;
      if (typeof detail === "string" && detail.trim()) return detail;
      if (Array.isArray(detail)) {
        const msgs = detail
          .map((d) => (d && typeof d === "object" ? (d as { msg?: unknown }).msg : null))
          .filter((m): m is string => typeof m === "string" && m.trim() !== "");
        if (msgs.length) return msgs.join("; ");
      }
    }
  } catch {
    // not JSON: fall through to the plain message
  }
  return VOICE_GENERIC_ERROR;
}

export async function call<T>(path: string, init: RequestInit = {}, json?: unknown): Promise<T> {
  const auth = await getAuthHeaders();
  const headers: Record<string, string> = { ...auth };
  if (json !== undefined) headers["Content-Type"] = "application/json";
  let res: Response;
  try {
    res = await fetch(`${BASE}${path}`, {
      ...init,
      headers,
      body: json !== undefined ? JSON.stringify(json) : init.body,
    });
  } catch {
    throw new Error("We could not reach Anril. Check your internet and try again.");
  }
  if (!res.ok) throw new Error(await readError(res));
  try {
    return (await res.json()) as T;
  } catch {
    throw new Error(VOICE_GENERIC_ERROR);
  }
}

/** The newest call on a person who pressed 1 (the callbacks board's fields). */
export type InterestedLastCall = {
  id: string;
  status: string | null;
  outcome: string | null;
  manual_status: string | null;
  created_at: string;
  caller_id: string | null;
};

/** One person who pressed 1 (GET /voice-campaigns/interested). Phone is already masked when the viewer may not see it. */
export type InterestedItem = {
  job_id: string;
  lead_id: string;
  name: string | null;
  phone: string;
  campaign_name: string | null;
  pressed_one_at: string | null;
  /** They rang the Bulk Calls number back, instead of pressing 1 on our call. */
  called_back: boolean;
  owner_caller_id: string | null;
  owner_name: string | null;
  can_take: boolean;
  take_over_at: string | null;
  called: boolean;
  last_call: InterestedLastCall | null;
};

export type InterestedList = {
  waiting: InterestedItem[];
  mine: InterestedItem[];
  others: InterestedItem[];
  done_today: InterestedItem[];
  /** True when a list was cut at 200 rows. */
  truncated?: boolean;
};

export const voiceCampaigns = {
  config: () => call<VoiceConfig>("/config"),

  groups: () => call<VoiceGroup[]>("/groups"),

  uploadAudio: (file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    return call<VoiceAudio>("/audio", { method: "POST", body: fd });
  },

  recordings: () => call<VoiceRecording[]>("/recordings"),

  uploadRecording: (file: File, name?: string) => {
    const fd = new FormData();
    fd.append("file", file);
    if (name?.trim()) fd.append("name", name.trim());
    return call<VoiceRecording>("/recordings", { method: "POST", body: fd });
  },

  renameRecording: (id: string, name: string) =>
    call<VoiceRecording>(`/recordings/${id}`, { method: "PATCH" }, { name }),

  deleteRecording: (id: string) => call<{ ok: boolean }>(`/recordings/${id}`, { method: "DELETE" }),

  useAsCallbackGreeting: (id: string) =>
    call<VoiceRecording>(`/recordings/${id}/callback-greeting`, { method: "PUT" }),

  stopCallbackGreeting: () => call<{ ok: boolean }>("/recordings/callback-greeting", { method: "DELETE" }),

  preview: (audience: VoiceAudience) => call<VoicePreview>("/preview", { method: "POST" }, audience),

  /** Send exactly one of audio_url (a fresh upload) or recording_id (a saved recording). */
  create: (body: {
    name: string;
    audio_url?: string;
    audio_seconds?: number;
    recording_id?: string;
    on_interested?: OnInterested;
    interested_assign?: InterestedAssign;
    key_actions?: VoiceKeyActions;
    mode?: "recording" | "ai";
    ai_settings?: AiSettings;
  } & VoiceAudience & VoiceAudienceSource) => call<VoiceDraft>("/", { method: "POST" }, body),

  /** scheduled_for: an ISO time with an offset, 2 minutes to 30 days ahead, inside the business's calling hours (the server checks). */
  start: (id: string, scheduledFor?: string) =>
    call<{ id: string; status: VoiceStatus; scheduled_for?: string | null }>(
      `/${id}/start`,
      { method: "POST" },
      scheduledFor ? { scheduled_for: scheduledFor } : undefined,
    ),

  stop: (id: string) => call<{ id: string; status: VoiceStatus }>(`/${id}/stop`, { method: "POST" }),

  /** Throw away a draft. The server refuses once it has started. */
  discard: (id: string) => call<{ id: string; status: VoiceStatus }>(`/${id}/discard`, { method: "POST" }),

  /** hidden: the campaigns taken off the list, instead of the ones on it. search: only names containing it. */
  list: (hidden = false, search = "") => {
    const q = new URLSearchParams({ ...(hidden ? { hidden: "true" } : {}), ...(search ? { q: search } : {}) }).toString();
    return call<{ campaigns: CampaignSummary[]; hidden_count: number }>(q ? `/?${q}` : "/");
  },

  /** Rename, or move the start time of a campaign still waiting to start. */
  update: (id: string, body: { name?: string; scheduled_for?: string }) =>
    call<{ id: string }>(`/${id}`, { method: "PATCH" }, body),

  /** Take one person who has not been rung yet out of the queue. */
  removeCall: (id: string, callId: string) => call<{ id: string }>(`/${id}/calls/${callId}/remove`, { method: "POST" }),

  /** Delete the ticked campaigns for good. `skipped` were calling or scheduled, so the server left them. */
  deleteMany: (ids: string[]) => call<{ deleted: string[]; skipped: number }>("/delete", { method: "POST" }, { ids }),

  hide: (id: string, hidden: boolean) => call<{ id: string; hidden: boolean }>(`/${id}/hide`, { method: "POST" }, { hidden }),

  get: (id: string, opts: { limit?: number; offset?: number; result?: VoiceResult; batch?: string; search?: string } = {}) => {
    const q = new URLSearchParams({ limit: String(opts.limit ?? 50), offset: String(opts.offset ?? 0) });
    if (opts.result) q.set("result", opts.result);
    if (opts.batch) q.set("batch", opts.batch);
    if (opts.search) q.set("q", opts.search);
    return call<CampaignDetail>(`/${id}?${q.toString()}`);
  },

  /** People who pressed 1, grouped for the Interested page. */
  interested: () => call<InterestedList>("/interested"),

  /** How many are waiting for someone to take them (the menu badge). */
  interestedCount: () => call<{ waiting: number }>("/interested/count"),

  /** How many people sit in each "Call again" tick box. */
  callAgainPreview: (id: string) => call<Record<CallAgainGroup, number>>(`/${id}/call-again/preview`),

  /** Ring those groups again in the same campaign; scheduled_for left out = now. */
  callAgain: (id: string, body: { groups: CallAgainGroup[]; scheduled_for?: string }) =>
    call<{ id: string; status: VoiceStatus; added: number; batch_id: string }>(`/${id}/call-again`, { method: "POST" }, body),

  /** What "+ Add numbers" would do: who is new, who is already in the campaign, who is skipped. */
  addNumbersPreview: (id: string, audience: VoiceAudience & VoiceAudienceSource) =>
    call<AddNumbersPreview>(`/${id}/numbers/preview`, { method: "POST" }, audience),

  /** Add people as a new batch. scheduled_for (done/stopped campaigns only) starts it later; left out = now. */
  addNumbers: (id: string, body: VoiceAudience & VoiceAudienceSource & { scheduled_for?: string }) =>
    call<AddNumbersResult>(`/${id}/numbers`, { method: "POST" }, body),
};

/* ---------- Minimal CSV read for "Upload a file" ---------- */

/** Split CSV text into rows of cells. Handles quotes, a BOM, and comma, semicolon or tab separators. */
function csvRows(text: string): string[][] {
  const src = text.replace(/^﻿/, "");
  const firstLine = src.split(/\r?\n/, 1)[0] ?? "";
  const sep = [",", ";", "\t"].reduce((best, s) =>
    firstLine.split(s).length > firstLine.split(best).length ? s : best, ",");
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = "";
  let quoted = false;
  for (let i = 0; i < src.length; i++) {
    const ch = src[i];
    if (quoted) {
      if (ch === '"' && src[i + 1] === '"') { cell += '"'; i++; }
      else if (ch === '"') quoted = false;
      else cell += ch;
    } else if (ch === '"') quoted = true;
    else if (ch === sep) { row.push(cell); cell = ""; }
    else if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && src[i + 1] === "\n") i++;
      row.push(cell);
      cell = "";
      if (row.some((c) => c.trim() !== "")) rows.push(row);
      row = [];
    } else cell += ch;
  }
  row.push(cell);
  if (row.some((c) => c.trim() !== "")) rows.push(row);
  return rows;
}

const MAX_EXTRA_COLUMNS = 5;
const RESERVED_KEYS = new Set(["vc_row", "vc_leg"]);

/** CSV header -> value key: lowercase, runs of non-alphanumerics become "_", trimmed, max 30. Null when unusable. */
export function contactKey(header: string): string | null {
  const key = header.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 30).replace(/_+$/, "");
  if (!key || !/^[a-z_]/.test(key) || RESERVED_KEYS.has(key)) return null;
  return key;
}

/** Read phone (and optional name, plus up to 5 extra columns as values) from a CSV. Throws a plain-words Error when there is no phone column. */
export async function readContactsCsv(file: File): Promise<VoiceContact[]> {
  const rows = csvRows(await file.text());
  if (rows.length === 0) throw new Error("This file is empty.");
  const head = rows[0].map((h) => h.trim().toLowerCase());
  const phoneAt = head.findIndex((h) => ["phone", "phone number", "mobile", "mobile number", "number"].includes(h));
  if (phoneAt < 0) throw new Error('We could not find a "phone" column in this file. Add a column named phone.');
  const nameAt = head.indexOf("name");
  const extras: { at: number; key: string }[] = [];
  rows[0].forEach((h, at) => {
    if (at === phoneAt || at === nameAt || extras.length >= MAX_EXTRA_COLUMNS) return;
    const key = contactKey(h);
    if (key && !extras.some((e) => e.key === key)) extras.push({ at, key });
  });
  const contacts: VoiceContact[] = [];
  for (const r of rows.slice(1)) {
    // Our own CSV exports write phones as ="+91..." so Excel keeps them whole.
    const phone = (r[phoneAt] ?? "").trim().replace(/^=/, "");
    if (!phone) continue;
    if (/^\d+(\.\d+)?e\+?\d+$/i.test(phone)) {
      throw new Error("Some phone numbers look like 9.19E+11. Format the phone column as text in Excel and save the file again.");
    }
    const name = nameAt >= 0 ? (r[nameAt] ?? "").trim() : "";
    const values: VoiceContactValues = {};
    for (const { at, key } of extras) {
      const v = (r[at] ?? "").trim();
      if (v) values[key] = v;
    }
    contacts.push({ phone, ...(name ? { name } : {}), ...(Object.keys(values).length ? { values } : {}) });
  }
  if (contacts.length === 0) throw new Error("There are no phone numbers in this file.");
  return contacts;
}

/** True when one comma-separated piece of a pasted line is a phone number, not a name. */
export function looksLikePhone(piece: string): boolean {
  // Only digits and the marks people write numbers with ("+91 98765 43210", "(044) 2345-6789"): any letter
  // means a name or an address, never a half-typed number we would dial ("abc9876543210", "Flat 4B").
  if (!/^\+?[\d\s().-]+$/.test(piece.trim())) return false;
  // 10 to 15 digits: a bare mobile, or one with 0 / 91 in front. Whether it can be CALLED (Indian mobile only)
  // is the server's call: a landline still counts as a number here, so it is never saved as someone's name,
  // and the count then says "1 number is not valid and will be skipped".
  const digits = piece.replace(/\D/g, "").length;
  return digits >= 10 && digits <= 15;
}

/** The Paste numbers box -> contacts. One person per line; a non-number piece right after a number is that number's name.
 *  "9876543210, Priya" -> 1 person with a name. "9876543210, 9811122233" -> 2 people. Empty text -> []. */
export function parsePastedContacts(text: string): VoiceContact[] {
  const contacts: VoiceContact[] = [];
  for (const line of text.split(/\r?\n/)) {
    let last: VoiceContact | null = null;   // the number on this line still waiting for a name
    for (const raw of line.split(/[,;\t]/)) {
      const piece = raw.trim();
      if (!piece) continue;
      if (looksLikePhone(piece)) {
        last = { phone: piece };
        contacts.push(last);
      } else if (last && !last.name) {
        last.name = piece.slice(0, 200);   // the server refuses the whole list over a longer name
      }
    }
  }
  return contacts;
}

/* ---------- Small helpers for the new-campaign steps ---------- */

/** Rupees per started minute of one answered call: the measured Piopiy rate (1 Dec 2026). */
export const RATE_PER_CALL_INR = 0.39;

/** The most a campaign can cost, in whole rupees (rounded up). Doubled when a press rings a telecaller, as that is a second call. */
export function estimateCostInr(people: number, ringsTelecaller: boolean): number {
  return Math.max(0, Math.ceil(people * RATE_PER_CALL_INR * (ringsTelecaller ? 2 : 1) - 1e-9));
}

/** One "Other keys" row on the confirm step. Empty strings mean "not picked yet". */
export type KeyRow = { key: string; action: VoiceKeyAction | "" };

export const OTHER_KEYS = ["0", "2", "3", "4", "5", "6", "7", "8", "9"];
export const MAX_KEY_ROWS = 3;

/** The rows that are fully filled in, as the key_actions the API wants. Undefined when there are none. */
export function buildKeyActions(rows: KeyRow[]): VoiceKeyActions | undefined {
  const out: VoiceKeyActions = {};
  for (const r of rows) {
    if (r.action && OTHER_KEYS.includes(r.key) && !(r.key in out)) out[r.key] = r.action;
  }
  return Object.keys(out).length ? out : undefined;
}

/** A plain sentence when a row is half filled in, otherwise null. */
export function keyRowsProblem(rows: KeyRow[]): string | null {
  return rows.some((r) => !r.key || !r.action) ? "Pick a key and an action for each row, or remove the row." : null;
}

/** True when any of the rows rings a telecaller. */
export function ringsTelecaller(onInterested: OnInterested, rows: KeyRow[]): boolean {
  return onInterested === "connect" || rows.some((r) => r.action === "connect");
}

/** The extra CSV columns kept for these people, in order, at most 5. */
export function keptColumns(contacts: VoiceContact[] | null): string[] {
  const seen: string[] = [];
  for (const c of contacts ?? []) {
    for (const k of Object.keys(c.values ?? {})) {
      if (!seen.includes(k) && seen.length < MAX_EXTRA_COLUMNS) seen.push(k);
    }
  }
  return seen;
}

const pad2 = (n: number) => String(n).padStart(2, "0");

/* Every Bulk Calls time is on the INDIA clock (the server also holds each business to its own calling hours,
   and answers a start time outside them with a 400 that names them), so the picker, the checks and the labels all use that one clock, whatever zone the browser is in. */
const IST_OFFSET_MS = 5.5 * 60 * 60 * 1000;
export const INDIA_TIME_ZONE = "Asia/Kolkata";

/** The most people one list can bring in (a new campaign, or one "+ Add numbers"). Same as the backend's MAX_PEOPLE. */
export const MAX_PEOPLE = 5000;

/** The sentence to show for a failed request. */
export function errText(err: unknown): string {
  return err instanceof Error ? err.message : "Something went wrong. Please try again.";
}

/** An instant as the India wall clock, in the form a datetime-local input wants ("2026-12-02T10:00"). */
export function indiaClock(d: Date): string {
  return new Date(d.getTime() + IST_OFFSET_MS).toISOString().slice(0, 16);
}

/** Tomorrow 10:00 am India time, in the form a datetime-local input wants. */
export function defaultScheduleValue(now: Date = new Date()): string {
  const india = new Date(now.getTime() + IST_OFFSET_MS);
  const next = new Date(Date.UTC(india.getUTCFullYear(), india.getUTCMonth(), india.getUTCDate() + 1, 10, 0));
  return next.toISOString().slice(0, 16);
}

/** A datetime-local value, read as INDIA time, to a full ISO time. Null when it is empty or not a date. */
export function scheduleIso(value: string): string | null {
  const m = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/.exec(value);
  if (!m) return null;
  const d = new Date(`${m[1]}T${m[2]}:00+05:30`);
  return Number.isNaN(d.getTime()) ? null : d.toISOString();
}

/** The first and last minute the picker allows, on the India clock: 5 minutes to 30 days from now. */
export function scheduleBounds(now: Date = new Date()): { min: string; max: string } {
  return { min: indiaClock(new Date(now.getTime() + 5 * 60_000)), max: indiaClock(new Date(now.getTime() + 30 * 86_400_000)) };
}

/** A plain sentence when the start time would be refused, otherwise null. The calling-hours window is each business's own setting, so only the server checks it. */
export function scheduleProblem(value: string, now: Date = new Date()): string | null {
  const iso = scheduleIso(value);
  if (!iso) return "Pick the day and time to start.";
  const at = new Date(iso).getTime();
  if (at < now.getTime() + 3 * 60_000) return "Pick a start time a few minutes from now, or choose Start now.";
  if (at > now.getTime() + 30 * 86_400_000) return "Pick a start time within the next 30 days.";
  return null;
}

/** The calling-hours sentence for a screen. `label` is /config's calling_hours ("10 am to 6 pm", "any time"),
    or missing before the config loads. Never wraps the label in brackets. */
export function callingHoursSentence(label: string | null | undefined, kind: "start" | "go_out"): string {
  const verb = kind === "start" ? "Calls can start" : "Calls go out";
  if (label === "any time") return `${kind === "start" ? "Calls can start" : "Calls can go out"} at any time.`;
  if (!label) return `${verb} only during your calling hours.`;
  return `${verb} only from ${label}.`;
}

/** The badge and the line under it while a running campaign's calls are held. */
export function waitingText(w: CampaignWaiting): { label: string; note: string } {
  if (w.reason === "after_hours") {
    const at = w.resumes_at ? indiaTimeText(w.resumes_at) : "";
    return {
      label: "Waiting for calling hours",
      note: `Calls only go out during your calling hours. The rest start ${at ? `on ${at}` : "when they open"}. You can leave this page.`,
    };
  }
  if (w.reason === "our_side") {
    return { label: "Paused", note: "Calling is paused on Anril's side. Your calls start by themselves once it is fixed. You don't need to do anything." };
  }
  return { label: "Waiting for a free line", note: "All phone lines are busy right now. Your calls start in a minute or two." };
}

/** A day and time on the India clock, e.g. "2 Dec, 10:00 am". Empty when there is none. */
export function indiaTimeText(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleString("en-IN", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit", hour12: true, timeZone: INDIA_TIME_ZONE });
}

/** Rupees the same way everywhere: up to 2 decimals, Indian commas. A missing number is zero. */
export function rupeesText(n: number | null | undefined): string {
  return `\u20b9${(n ?? 0).toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
}

/** Seconds as m:ss, or null when unknown. */
export function clockText(seconds: number | null | undefined): string | null {
  if (seconds == null || !Number.isFinite(seconds)) return null;
  const s = Math.max(0, Math.round(seconds));
  return `${Math.floor(s / 60)}:${pad2(s % 60)}`;
}
