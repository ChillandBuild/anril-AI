// Configuration drafts kept in this browser, one list per tenant. Nothing here reaches a server.
import { exportDraft, importDraft, type ConfigDraft } from "./config-draft";

export const DRAFT_STORE_KEY = "memory-lab-drafts-v1";

export type DraftStorage = Pick<Storage, "getItem" | "setItem">;

type Book = Record<string, unknown[]>;

function readBook(store: DraftStorage): { book: Book; corrupt: boolean } {
  let raw: string | null;
  try { raw = store.getItem(DRAFT_STORE_KEY); } catch { return { book: {}, corrupt: true }; }
  if (raw === null) return { book: {}, corrupt: false };
  try {
    const v: unknown = JSON.parse(raw);
    if (typeof v !== "object" || v === null || Array.isArray(v)) return { book: {}, corrupt: true };
    return { book: v as Book, corrupt: false };
  } catch { return { book: {}, corrupt: true }; }
}

const listOf = (book: Book, tenantId: string) =>
  Object.hasOwn(book, tenantId) && Array.isArray(book[tenantId]) ? book[tenantId] : [];

const check = (entry: unknown) => importDraft(JSON.stringify(entry) ?? "");

export function loadDrafts(store: DraftStorage, tenantId: string): { drafts: ConfigDraft[]; problems: string[] } {
  const { book, corrupt } = readBook(store);
  if (corrupt) return { drafts: [], problems: ["The saved drafts in this browser could not be read. Saving a draft will replace them."] };
  const drafts: ConfigDraft[] = [];
  let bad = 0;
  for (const entry of listOf(book, tenantId)) {
    const r = check(entry);
    if (r.ok && !drafts.some((d) => d.name === r.draft.name)) drafts.push(r.draft);
    else bad += 1;
  }
  return { drafts, problems: bad ? [`${bad} saved ${bad === 1 ? "draft is" : "drafts are"} damaged or out of date and ${bad === 1 ? "was" : "were"} ignored.`] : [] };
}

/** Empty = the draft can be saved and will read back the same. */
export function unsavable(d: ConfigDraft): string[] {
  const r = importDraft(exportDraft(d));
  return r.ok ? [] : r.errors;
}

const nameOf = (entry: unknown) => (typeof entry === "object" && entry !== null ? (entry as { name?: unknown }).name : undefined);

/** Ignored entries and other tenants' lists are written back untouched. */
function write(store: DraftStorage, book: Book, tenantId: string, list: unknown[]): string | null {
  try {
    store.setItem(DRAFT_STORE_KEY, JSON.stringify({ ...book, [tenantId]: list }));
    return null;
  } catch { return "This browser refused to store the draft (storage is full or turned off)."; }
}

/** `replaces` = the saved name being edited, or null for a new draft. Returns an error, or null when stored. */
export function saveDraft(store: DraftStorage, tenantId: string, d: ConfigDraft, replaces: string | null): string | null {
  const errors = unsavable(d);
  if (errors.length) return errors.join(" ");
  const { book } = readBook(store);
  const list = listOf(book, tenantId);
  if (d.name !== replaces && list.some((e) => nameOf(e) === d.name)) return "Another saved draft already has this name.";
  const at = replaces === null ? -1 : list.findIndex((e) => nameOf(e) === replaces && check(e).ok);
  return write(store, book, tenantId, at < 0 ? [...list, d] : list.map((e, i) => (i === at ? d : e)));
}

export function deleteDraft(store: DraftStorage, tenantId: string, name: string): string | null {
  const { book } = readBook(store);
  return write(store, book, tenantId, listOf(book, tenantId).filter((e) => !(nameOf(e) === name && check(e).ok)));
}

/** A free name, for copies and imports. */
export function freeName(wanted: string, taken: string[]): string {
  let name = wanted.slice(0, 80);
  for (let i = 2; taken.includes(name); i++) name = `${wanted.slice(0, 74)} (${i})`;
  return name;
}

export function diffDrafts(a: ConfigDraft, b: ConfigDraft): { field: string; a: string; b: string }[] {
  const flat = (d: ConfigDraft): [string, string][] =>
    Object.entries(d).flatMap(([k, v]): [string, string][] =>
      typeof v === "object"
        ? Object.entries(v as Record<string, string>).map(([c, m]): [string, string] => [`${k}.${c}`, m])
        : [[k, String(v)]]);
  const other = Object.fromEntries(flat(b));
  return flat(a)
    .filter(([k, v]) => k !== "name" && k !== "version" && other[k] !== v)
    .map(([field, v]) => ({ field, a: v, b: other[field] }));
}
