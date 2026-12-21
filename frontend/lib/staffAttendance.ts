import { API_URL, apiFetch, errorDetailText, getAuthHeaders } from "@/lib/api";

/* Staff Attendance (all staff, on WhatsApp). Not the telecallers' attendance in Team > Attendance.
 * Every answer of `page` is described in backend/app/staff_attendance/views.py, one function per screen. */

const BASE = "/api/v1/staff-attendance";

export interface AttendanceMe {
  name: string;
  role: "owner" | "hr" | "branch_manager";
  role_name: string;
  company: string;
  /** What this login may do now (backend/app/staff_attendance/access.py). The server checks every request again. */
  can: string[];
  office: number | null;
  offices: { id: number; name: string }[];
  /** Today in India, "2026-12-22". */
  today: string;
  number: string;
}

export type Query = Record<string, string | number | null | undefined>;

/** `branch=all` in Reports and the printable month: all offices, whatever office is picked at the top (an empty filter is not
 * sent, so it could not say this). views.py _report_office: "branch" is sent, _id("all") is 0, no office has id 0 → every office. */
export const ALL_OFFICES = "all";
export type Form = Record<string, string | number | boolean | null | undefined>;

/** Changes that go over many people (a WhatsApp message each, a whole week, every waiting request) can take longer than
 * apiFetch's 15 s for a change. Names: ACTIONS in backend/app/routes/staff_attendance.py. */
const LONG_MS = 120_000;
const LONG_ACTIONS = new Set(["approve-all", "salary-send", "roster-save", "roster-copy"]);

function url(path: string, query: Query = {}): string {
  const qs = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) if (value !== null && value !== undefined && value !== "") qs.set(key, String(value));
  const text = qs.toString();
  return `${BASE}/${path}${text ? `?${text}` : ""}`;
}

async function raw(path: string, init: RequestInit = {}): Promise<Response> {
  const res = await fetch(`${API_URL}${path}`, { ...init, headers: await getAuthHeaders() });
  if (!res.ok) {
    const err = await res.json().catch(() => null);
    const error = new Error(errorDetailText(err?.detail, "That did not work. Please try again.")) as Error & { status?: number };
    error.status = res.status;
    throw error;
  }
  return res;
}

export const attendance = {
  me: (office?: number | null) => apiFetch<AttendanceMe>(url("me", { office })),
  page: <T>(name: string, query: Query = {}) => apiFetch<T>(url(`page/${name}`, query)),
  act: <T = unknown>(name: string, form: Form = {}, office?: number | null) =>
    apiFetch<T & { ok: true; welcome?: "sent" | "failed" }>(url(`do/${name}`, { office }), { method: "POST", body: JSON.stringify(form) },
      LONG_ACTIONS.has(name) ? LONG_MS : undefined),
  /** Save a file: "excel" | "staff-template" | "roster-template". The server names it. */
  download: async (name: string, query: Query = {}) => {
    const res = await raw(url(`file/${name}`, query));
    const fileName = /filename="([^"]+)"/.exec(res.headers.get("content-disposition") ?? "")?.[1] ?? "attendance.xlsx";
    const link = document.createElement("a");
    link.href = URL.createObjectURL(await res.blob());
    link.download = fileName;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(link.href);
  },
  upload: async <T>(what: "staff" | "roster", file: File, query: Query = {}): Promise<T> => {
    const body = new FormData();
    body.set("file", file);
    return (await raw(url(`import/${what}`, query), { method: "POST", body })).json();
  },
  confirmImport: (rows: unknown[][], file: string) =>
    apiFetch<{ ok: true; added: number; skipped: number }>(`${BASE}/import/staff/confirm`, { method: "POST", body: JSON.stringify({ rows, file }) },
      LONG_MS),
  /** The selfie of one check-in. The caller revokes the address when it is done with it. */
  selfie: async (markId: number) => URL.createObjectURL(await (await raw(`${BASE}/selfie/${markId}`)).blob()),
  driveConnect: () => apiFetch<{ url: string }>(`${BASE}/drive/connect`, { method: "POST" }),
  driveFinish: (code: string, state: string) =>
    apiFetch<{ ok: true; email: string }>(`${BASE}/drive/finish`, { method: "POST", body: JSON.stringify({ code, state }) }),
};
