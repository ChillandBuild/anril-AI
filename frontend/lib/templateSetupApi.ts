import { apiFetch, getAuthHeaders } from "@/lib/api";

// Templates > Set up templates. Backend: app/routes/template_setup.py (rules in app/services/template_setup.py).

export type SetupStatus = "MISSING" | "PENDING" | "APPROVED" | "REJECTED" | "PAUSED" | "DISABLED";
export type HeaderType = "NONE" | "TEXT" | "IMAGE" | "DOCUMENT" | "VIDEO";
export type FileSource = "fixed" | "record" | "anril";

export interface SetupHeader {
  type: HeaderType;
  locked: boolean;
  text: string;
  source: FileSource;
}

export interface SetupTemplate {
  key: string;
  group: string;
  title: string;
  purpose: string;
  feature: string;
  name: string;
  category: string;
  status: SetupStatus;
  needed: boolean;
  new: boolean;
  variant_of: string | null;
  picked: string | null;
  own_page: boolean;
  /** WhatsApp writes the words (the login code): shown, never edited. */
  fixed?: boolean;
  /** People agree to these words (the staff welcome): sent as they are. */
  words_locked?: boolean;
  rejection_reason: string | null;
  /** Wording with {{1}}.. blanks. */
  body: string;
  /** One example per blank. */
  examples: string[];
  /** What each blank is, e.g. "Customer name". */
  labels: string[];
  buttons: string[];
  header: SetupHeader;
  footer: string;
  file_sources: FileSource[];
  /** False while this message's sender can't carry a header yet: show None, locked. */
  headers_allowed: boolean;
}

export interface SetupChecklistRow {
  feature: string;
  label: string;
  templates: { key: string; title: string; status: SetupStatus }[];
}

export interface SetupGroup {
  key: string;
  title: string;
  hint: string;
}

export interface SetupView {
  connected: boolean;
  todo: number;
  checklist: SetupChecklistRow[];
  off: string[];
  groups: SetupGroup[];
  templates: SetupTemplate[];
}

export interface SubmitItem {
  key: string;
  body?: string;
  header?: { type: HeaderType; text?: string; source?: FileSource; sample_handle?: string };
  footer?: string;
}

export interface SubmitResult {
  key: string;
  ok: boolean;
  status?: string;
  problem?: string;
}

export interface SubmitResponse extends SetupView {
  results: SubmitResult[];
}

const API_URL = process.env.NEXT_PUBLIC_API_URL || "https://aira-ai-5tfr.onrender.com";

export const getSetup = () => apiFetch<SetupView>("/api/v1/templates/setup");

export const submitSetup = (items: SubmitItem[]) =>
  apiFetch<SubmitResponse>("/api/v1/templates/setup/submit", { method: "POST", body: JSON.stringify({ items }) });

/** Limits Meta enforces on the sample file of a header. */
export const SAMPLE_LIMITS: Record<"IMAGE" | "DOCUMENT" | "VIDEO", { label: string; maxBytes: number; accept: string; hint: string }> = {
  IMAGE: { label: "Picture", maxBytes: 5 * 1024 * 1024, accept: "image/jpeg,image/png", hint: "JPG or PNG, up to 5 MB" },
  DOCUMENT: { label: "PDF", maxBytes: 50 * 1024 * 1024, accept: "application/pdf", hint: "PDF, up to 50 MB" },
  VIDEO: { label: "Video", maxBytes: 16 * 1024 * 1024, accept: "video/mp4", hint: "MP4, up to 16 MB" },
};

export async function uploadHeaderSample(file: File): Promise<{ header_handle: string }> {
  const fd = new FormData();
  fd.append("file", file);
  const res = await fetch(`${API_URL}/api/v1/templates/upload-media`, { method: "POST", body: fd, headers: await getAuthHeaders() });
  if (!res.ok) {
    const err = await res.json().catch(() => null);
    throw new Error(typeof err?.detail === "string" ? err.detail : "Couldn't upload that file. Try again.");
  }
  return res.json();
}

/** The page that owns the wording of a template, when it is not edited here. */
export const OWN_PAGE_LINKS: Record<string, string> = {
  evening_summary: "/dashboard/automations",
  back_in_stock: "/dashboard/catalog?tab=stock-asks",
};

export type Piece = { kind: "text"; text: string } | { kind: "blank"; n: number };

/** Splits "Hi {{1}}, bill {{2}}" into fixed words and blanks. */
export function splitBody(body: string): Piece[] {
  const out: Piece[] = [];
  const re = /\{\{(\d+)\}\}/g;
  let last = 0;
  let m: RegExpExecArray | null;
  while ((m = re.exec(body)) !== null) {
    out.push({ kind: "text", text: body.slice(last, m.index) });
    out.push({ kind: "blank", n: Number(m[1]) });
    last = m.index + m[0].length;
  }
  out.push({ kind: "text", text: body.slice(last) });
  return out;
}

export function joinBody(pieces: Piece[]): string {
  return pieces.map((p) => (p.kind === "text" ? p.text : `{{${p.n}}}`)).join("");
}

/** Why WhatsApp would refuse this wording; "" when fine. */
export function bodyProblem(pieces: Piece[]): string {
  const first = pieces[0];
  const last = pieces[pieces.length - 1];
  if (first.kind === "text" && !first.text.trim()) return "WhatsApp refuses a message that starts with a blank. Add a few words before the first blank.";
  if (last.kind === "text" && !last.text.replace(/[.\s]/g, "")) return "WhatsApp refuses a message that ends with a blank. Add a few words after the last blank.";
  for (let i = 1; i < pieces.length - 1; i++) {
    const p = pieces[i];
    if (p.kind === "text" && !p.text.trim()) return "Two blanks side by side: put at least one word between them.";
  }
  return "";
}
