import { API_URL, getAuthHeaders } from "@/lib/api";

/* Bulk Calls (voice campaigns): typed calls to /api/v1/voice-campaigns. */

const BASE = `${API_URL}/api/v1/voice-campaigns`;

export type VoiceConfig = {
  enabled: boolean;
  caller_id: string | null;
  at_a_time: number;
  calling_hours: string;
  /** Missing on an older backend: read it through telecallersOf(). */
  telecallers?: Partial<VoiceTelecallers>;
};

/** What a press of 1 does: add to the call-back list, or ring a free telecaller right away. */
export type OnInterested = "callback" | "connect";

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

export type VoiceAudio = { audio_url: string; audio_seconds: number | null; file_name: string };

/** A saved group as the Bulk Calls picker sees it: name and size only (GET /voice-campaigns/groups). */
export type VoiceGroup = { id: string; name: string; member_count: number };

export type VoiceContact = { phone: string; name?: string };

export type VoiceAudience = { group_id?: string; contacts?: VoiceContact[] };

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

export type VoiceStatus = "draft" | "running" | "stopped" | "done";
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
};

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
};

export type CampaignDetail = { campaign: CampaignSummary; calls: VoiceCall[]; total_calls: number };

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

async function call<T>(path: string, init: RequestInit = {}, json?: unknown): Promise<T> {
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

export const voiceCampaigns = {
  config: () => call<VoiceConfig>("/config"),

  groups: () => call<VoiceGroup[]>("/groups"),

  uploadAudio: (file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    return call<VoiceAudio>("/audio", { method: "POST", body: fd });
  },

  preview: (audience: VoiceAudience) => call<VoicePreview>("/preview", { method: "POST" }, audience),

  create: (body: { name: string; audio_url: string; audio_seconds?: number; on_interested?: OnInterested } & VoiceAudience) =>
    call<VoiceDraft>("/", { method: "POST" }, body),

  start: (id: string) => call<{ id: string; status: VoiceStatus }>(`/${id}/start`, { method: "POST" }),

  stop: (id: string) => call<{ id: string; status: VoiceStatus }>(`/${id}/stop`, { method: "POST" }),

  list: () => call<{ campaigns: CampaignSummary[] }>("/"),

  get: (id: string, opts: { limit?: number; offset?: number; result?: VoiceResult } = {}) => {
    const q = new URLSearchParams({ limit: String(opts.limit ?? 50), offset: String(opts.offset ?? 0) });
    if (opts.result) q.set("result", opts.result);
    return call<CampaignDetail>(`/${id}?${q.toString()}`);
  },

  callNoAnswersAgain: (id: string) => call<VoiceDraft>(`/${id}/call-no-answers-again`, { method: "POST" }),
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

/** Read phone (and optional name) from a CSV. Throws a plain-words Error when there is no phone column. */
export async function readContactsCsv(file: File): Promise<VoiceContact[]> {
  const rows = csvRows(await file.text());
  if (rows.length === 0) throw new Error("This file is empty.");
  const head = rows[0].map((h) => h.trim().toLowerCase());
  const phoneAt = head.findIndex((h) => ["phone", "phone number", "mobile", "mobile number", "number"].includes(h));
  if (phoneAt < 0) throw new Error('We could not find a "phone" column in this file. Add a column named phone.');
  const nameAt = head.indexOf("name");
  const contacts: VoiceContact[] = [];
  for (const r of rows.slice(1)) {
    // Our own CSV exports write phones as ="+91..." so Excel keeps them whole.
    const phone = (r[phoneAt] ?? "").trim().replace(/^=/, "");
    if (!phone) continue;
    if (/^\d+(\.\d+)?e\+?\d+$/i.test(phone)) {
      throw new Error("Some phone numbers look like 9.19E+11. Format the phone column as text in Excel and save the file again.");
    }
    const name = nameAt >= 0 ? (r[nameAt] ?? "").trim() : "";
    contacts.push(name ? { phone, name } : { phone });
  }
  if (contacts.length === 0) throw new Error("There are no phone numbers in this file.");
  return contacts;
}
