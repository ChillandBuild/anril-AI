// A reviewer's own notes, kept in this browser only. Strings in, strings out: the screen does the storage calls.
// They never change an evaluation file, and one client's notes are never read under another.

export const NOTES_KEY = "memory-lab-notes-v1";
export const MAX_NOTE_CHARS = 2000;
export const VERDICTS = { agree: "Agree", disagree: "Disagree", unsure: "Unsure" } as const;
export type Verdict = keyof typeof VERDICTS;

export interface ReviewNote {
  verdict: Verdict;
  text: string;
  updatedAt: string;
}
/** tenant id -> case id -> note */
export type NoteStore = Record<string, Record<string, ReviewNote>>;

const isObj = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);
const safeKey = (k: string) => k !== "__proto__" && k !== "constructor" && k !== "prototype";

function readNote(v: unknown): ReviewNote | null {
  if (!isObj(v)) return null;
  const { verdict, text, updatedAt } = v;
  if (typeof verdict !== "string" || !Object.hasOwn(VERDICTS, verdict)) return null;
  if (typeof text !== "string" || text.length > MAX_NOTE_CHARS || typeof updatedAt !== "string") return null;
  return { verdict: verdict as Verdict, text, updatedAt };
}

/** Good entries are kept; `problem` says what was left out. */
export function readStore(raw: string | null): { store: NoteStore; problem: string | null } {
  if (raw === null) return { store: {}, problem: null };
  const broken = { store: {}, problem: "The notes saved in this browser are damaged, so they are not shown." };
  let value: unknown;
  try { value = JSON.parse(raw); } catch { return broken; }
  if (!isObj(value)) return broken;
  let skipped = 0;
  const store: NoteStore = {};
  for (const [tenant, cases] of Object.entries(value)) {
    if (!safeKey(tenant) || !isObj(cases)) { skipped++; continue; }
    const kept: Record<string, ReviewNote> = {};
    for (const [id, entry] of Object.entries(cases)) {
      const note = readNote(entry);
      if (note && safeKey(id)) kept[id] = note;
      else skipped++;
    }
    store[tenant] = kept;
  }
  return { store, problem: skipped ? `${skipped} damaged saved notes are not shown.` : null };
}

export const notesFor = (store: NoteStore, tenantId: string): Record<string, ReviewNote> =>
  Object.hasOwn(store, tenantId) ? store[tenantId] : {};

/** null removes the note. Text is stored exactly as typed, or refused. */
export function setNote(store: NoteStore, tenantId: string, caseId: string, note: ReviewNote | null): NoteStore {
  if (note && note.text.length > MAX_NOTE_CHARS) throw new Error(`A note can hold ${MAX_NOTE_CHARS} characters.`);
  const mine = { ...notesFor(store, tenantId) };
  if (note) mine[caseId] = note;
  else delete mine[caseId];
  return { ...store, [tenantId]: mine };
}

export function exportNotes(store: NoteStore, tenantId: string): string {
  return JSON.stringify({ format: NOTES_KEY, tenantId, notes: notesFor(store, tenantId) }, null, 2);
}

/** All or nothing. Where both sides have a note for a case, the newer one is kept. */
export function importNotes(
  store: NoteStore, tenantId: string, text: string,
): { ok: true; store: NoteStore; added: number; kept: number } | { ok: false; error: string } {
  const fail = (error: string) => ({ ok: false as const, error });
  let value: unknown;
  try { value = JSON.parse(text); } catch { return fail("This file is not valid JSON."); }
  if (!isObj(value) || value.format !== NOTES_KEY || !isObj(value.notes)) return fail("This is not a Memory Lab notes file.");
  if (value.tenantId !== tenantId) return fail("These notes belong to another client, so they were not imported.");
  let next = store;
  let added = 0;
  let kept = 0;
  for (const [id, entry] of Object.entries(value.notes)) {
    const note = readNote(entry);
    if (!note || !safeKey(id)) return fail(`Nothing was imported: a note is damaged or longer than ${MAX_NOTE_CHARS} characters.`);
    const mine = notesFor(next, tenantId);
    if (Object.hasOwn(mine, id) && mine[id].updatedAt >= note.updatedAt) { kept++; continue; }
    next = setNote(next, tenantId, id, note);
    added++;
  }
  return { ok: true, store: next, added, kept };
}
