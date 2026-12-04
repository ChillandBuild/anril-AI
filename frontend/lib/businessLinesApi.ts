import { apiFetch } from "@/lib/api";
import { resetBusinessLines } from "@/lib/businessLinesCache";

/** Businesses on one WhatsApp number (backend routes/business_lines.py). */
export type BusinessLine = { id: string; name: string; blurb: string; about: string; position: number; active: boolean };
export type BusinessLinesState = { enabled: boolean; welcome: string; lines: BusinessLine[] };
export type BusinessLineFields = { name: string; blurb: string; about: string };

export const MAX_BUSINESSES = 10;
export const NAME_MAX = 20;
export const BLURB_MAX = 72;
export const ABOUT_MAX = 4000;
export const WELCOME_MAX = 300;
export const DEFAULT_WELCOME = "Welcome! What are you here for?";

const BASE = "/api/v1/business-lines";
// Every successful change forgets the shared read (lib/businessLinesCache.ts), so the next screen shows it.
const send = <T>(path: string, method: string, body?: unknown) =>
  apiFetch<T>(`${BASE}${path}`, body === undefined ? { method } : { method, body: JSON.stringify(body) }).then((r) => {
    resetBusinessLines();
    return r;
  });

export const businessLinesApi = {
  get: () => apiFetch<BusinessLinesState>(`${BASE}/`),
  saveSettings: (body: { enabled: boolean; welcome: string }) =>
    send<{ enabled: boolean; welcome: string }>("/settings", "PUT", body),
  add: (body: BusinessLineFields) => send<BusinessLine>("/", "POST", body),
  update: (id: string, body: Partial<BusinessLineFields & { position: number; active: boolean }>) =>
    send<BusinessLine>(`/${id}`, "PATCH", body),
  archive: (id: string) => send<BusinessLine>(`/${id}`, "DELETE"),
  setLeadLine: (leadId: string, lineId: string | null) =>
    send<{ lead_id: string; business_line_id: string | null }>(`/leads/${leadId}`, "PATCH", { business_line_id: lineId }),
};

/** Why this name cannot be used, in plain words, or null when it is fine. `existing` = the OTHER businesses' names. */
export function lineError(name: string, existing: string[]): string | null {
  const n = name.trim();
  if (!n) return "Add a name";
  if (n.length > NAME_MAX) return "Keep it to 20 letters (WhatsApp button limit)";
  if (existing.some((e) => e.trim().toLowerCase() === n.toLowerCase())) return "You already have this one";
  return null;
}
