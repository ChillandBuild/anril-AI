import type { FileSource, HeaderType, Piece, SetupStatus, SetupTemplate, SubmitItem } from "@/lib/templateSetupApi";
import { bodyProblem, joinBody, splitBody } from "@/lib/templateSetupApi";

/** What the owner has typed and picked for one template on the Set up page. */
export interface Draft {
  selected: boolean;
  pieces: Piece[];
  headerType: HeaderType;
  headerText: string;
  source: FileSource;
  sampleHandle: string | null;
  sampleName: string | null;
  footer: string;
}

export const MEDIA_TYPES: HeaderType[] = ["IMAGE", "DOCUMENT", "VIDEO"];

export const HEADER_CHOICES: { type: HeaderType; label: string }[] = [
  { type: "NONE", label: "None" },
  { type: "TEXT", label: "Text" },
  { type: "IMAGE", label: "Picture" },
  { type: "DOCUMENT", label: "PDF" },
  { type: "VIDEO", label: "Video" },
];

export const SOURCE_LABELS: Record<FileSource, string> = {
  fixed: "Same file for everyone",
  record: "Each customer's own file",
  anril: "Anril makes it",
};

export const STATUS_TEXT: Record<SetupStatus, { label: string; cls: string }> = {
  APPROVED: { label: "Approved", cls: "bg-emerald-50 text-emerald-700" },
  PENDING: { label: "Waiting for WhatsApp", cls: "bg-amber-50 text-amber-700" },
  REJECTED: { label: "Rejected", cls: "bg-red-50 text-red-700" },
  PAUSED: { label: "Paused", cls: "bg-red-50 text-red-700" },
  DISABLED: { label: "Turned off by WhatsApp", cls: "bg-red-50 text-red-700" },
  MISSING: { label: "Not set up", cls: "bg-slate-100 text-slate-600" },
};

/** Approved and waiting templates are not sent again. (A template whose wording lives on another page can still be sent from here.) */
export function isSelectable(t: SetupTemplate): boolean {
  return t.status !== "APPROVED" && t.status !== "PENDING";
}

export function initDraft(t: SetupTemplate): Draft {
  const h = t.header;
  return {
    selected: t.needed && !t.picked && isSelectable(t),
    pieces: splitBody(t.body),
    headerType: h.type,
    headerText: h.text,
    source: h.source,
    sampleHandle: null,
    sampleName: null,
    footer: t.footer,
  };
}

export function toSubmitItem(t: SetupTemplate, d: Draft): SubmitItem {
  if (t.own_page || t.fixed) return { key: t.key };
  const item: SubmitItem = { key: t.key, body: joinBody(d.pieces).replace(/\s*\u23ce\s*/g, "\n"), footer: d.footer };
  if (!t.header.locked) {
    const media = MEDIA_TYPES.includes(d.headerType);
    item.header = {
      type: d.headerType,
      ...(d.headerType === "TEXT" ? { text: d.headerText } : {}),
      ...(media ? { source: d.source } : {}),
      ...(media && d.sampleHandle ? { sample_handle: d.sampleHandle } : {}),
    };
  }
  return item;
}

export function draftProblem(t: SetupTemplate, d: Draft): string {
  if (t.own_page || t.fixed) return "";
  const body = bodyProblem(d.pieces);
  if (body) return body;
  if (!t.header.locked && d.headerType === "TEXT" && !d.headerText.trim()) return "Type the header text, or choose None.";
  if (!t.header.locked && MEDIA_TYPES.includes(d.headerType) && d.source !== "anril" && !d.sampleHandle) {
    return "Upload a sample file first: WhatsApp checks the layout with it.";
  }
  return "";
}

export function prettify(key: string): string {
  const s = key.replace(/_/g, " ").trim();
  return s.charAt(0).toUpperCase() + s.slice(1);
}
