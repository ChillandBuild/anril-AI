// v9.2 P63: one Reach campaign from a saved group + a notebook scan + a file. Pure helpers (unit-tested).
// Consent stays per list: every row carries its own list's answer from Step 2. The server keeps the STRICTER
// answer for a number found in two lists and sends it once (routes/upload.py bulk_send + reach_preview).

export type Lead = { phone: string; name?: string; extra_cols?: Record<string, string> };
export type BulkLeadItem = { phone: string; name?: string; opt_in_source: string; extra_cols: Record<string, string> };
export type SourceKind = "group" | "notebook" | "file";
/** A group's people are read by the server with their own consent (optIn null); `count` is its member count. */
export type ReachSource = { kind: SourceKind; label: string; rows: Lead[]; optIn: string | null; count?: number };
export type SourceCounts = Record<SourceKind, number>;

const KINDS: SourceKind[] = ["group", "notebook", "file"];
const fmt = (n: number) => n.toLocaleString("en-IN");

/** The rows the browser sends (notebook and file, each tagged with its own list's answer) and the count per source. */
export function combineSources(sources: ReachSource[]): { leads: BulkLeadItem[]; counts: SourceCounts } {
  const counts: SourceCounts = { group: 0, notebook: 0, file: 0 };
  const leads: BulkLeadItem[] = [];
  for (const s of sources) {
    counts[s.kind] += s.count ?? s.rows.length;
    if (s.kind === "group" || s.optIn === null) continue;
    for (const r of s.rows) {
      if (!r.phone) continue;
      leads.push({ phone: r.phone, name: r.name, opt_in_source: s.optIn, extra_cols: r.extra_cols ?? {} });
    }
  }
  return { leads, counts };
}

/** "Selected: 142 from group + 286 from notebook + 572 from file = 1,000 people. Repeats are removed in Step 3." */
export function selectedLine(counts: SourceCounts): string {
  const parts = KINDS.filter((k) => counts[k] > 0).map((k) => `${fmt(counts[k])} from ${k}`);
  if (!parts.length) return "Nobody selected yet. Pick a group, scan a notebook or upload a file.";
  const total = KINDS.reduce((sum, k) => sum + Math.max(0, counts[k]), 0);
  return `Selected: ${parts.join(" + ")} = ${fmt(total)} ${total === 1 ? "person" : "people"}. Repeats are removed in Step 3.`;
}

/** The campaign's list name in History: the uploaded file as before, plus the notebook when there is one. */
export function campaignFileName(fileName: string | null, notebookCount: number): string | null {
  if (notebookCount <= 0) return fileName;
  return fileName ? `${fileName} + notebook (${fmt(notebookCount)})` : `Notebook scan (${fmt(notebookCount)})`;
}

/** Which kind of message each Step 2 answer suits, for the browser's warning only (an offer to people who only
 *  enquired). The server guards WHO gets a message: a "Not sure" or empty answer is never sent. */
export function consentKind(optIn: string): "marketing" | "utility" | "blocked" {
  if (optIn === "website_form" || optIn === "click_to_wa_ad") return "marketing";
  if (optIn === "previous_enquiry" || optIn === "offline_event" || optIn === "imported") return "utility";
  return "blocked";
}

/** Meta's WhatsApp ID, e.g. "IN.13491208655302741918" (same shape the server accepts). */
const WA_ID = /^[A-Z]{2}\.(ENT\.)?[A-Za-z0-9]{1,128}$/;

/** One form per person, the server's send key (routes/upload.py _normalize_phone): keep digits and "+", drop leading
 *  "+" and zeros, a 10-digit number starting 6-9 is Indian (+91), 8-15 digits otherwise. "98765 43210 (mob)" counts. */
export function phoneKey(raw: string): string | null {
  const text = (raw ?? "").trim();
  if (!text) return null;
  if (WA_ID.test(text)) return text; // a WhatsApp ID (no phone from Meta) is already one person's key
  const kept = text.replace(/[^\d+]/g, "");
  if (!kept) return null;
  const d = kept.replace(/^\++/, "").replace(/^0+/, "");
  if (d.length === 10 && "6789".includes(d[0])) return `+91${d}`;
  if (d.length === 12 && d.startsWith("91") && "6789".includes(d[2])) return `+${d}`;
  return d.length >= 8 && d.length <= 15 ? `+${d}` : null;
}

/** How many different people (numbers or WhatsApp IDs) the lists hold together (a repeat across or inside lists counts once). */
export function differentNumbers(leads: { phone: string }[]): number {
  return new Set(leads.map((l) => phoneKey(l.phone)).filter(Boolean)).size;
}

/** A {{n}} mapped to a file column that another list's rows don't have: those people would get the stand-in word
 *  "Customer" there, so the owner must map it to the name or leave it empty. Notebook rows carry a name and a phone
 *  (under the file's own name/phone columns too); a group's people carry only "Name" and "Phone", and {{1}} falls back
 *  to their name (`firstSlotColumns`). `nameColumn` null: the file has no column they share, so only "leave it empty". */
export function listVariableProblem(
  mapping: string[], columns: string[], nameColumn: string | null, who: "notebook" | "group",
  firstSlotColumns: string[] = [],
): string | null {
  const people = who === "group" ? "People from your group" : "Notebook people";
  for (let i = 0; i < mapping.length; i++) {
    const col = mapping[i];
    if (!col || columns.includes(col) || (i === 0 && firstSlotColumns.includes(col))) continue;
    const fix = nameColumn ? `Map {{${i + 1}}} to ${nameColumn} or leave it empty.` : `Leave {{${i + 1}}} empty.`;
    return `${people} have no "${col}". ${fix}`;
  }
  return null;
}
