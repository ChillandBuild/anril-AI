"use client";
// Local review notes: this browser only.
import { useCallback, useEffect, useState } from "react";
import { Download, Upload } from "lucide-react";
import {
  MAX_NOTE_CHARS, NOTES_KEY, VERDICTS, exportNotes, importNotes, notesFor, readStore, setNote,
  type NoteStore, type ReviewNote, type Verdict,
} from "@/lib/memory-lab/annotations";
import { Note, buttonClass, inputClass } from "../_ui/ui";

const MAX_NOTES_FILE = 5_000_000;
const BLOCKED = "This browser does not allow saving here, so notes cannot be kept.";

export function useReviewNotes(tenantId: string) {
  const [store, setStore] = useState<NoteStore>({});
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    try {
      const read = readStore(window.localStorage.getItem(NOTES_KEY));
      setStore(read.store);
      setProblem(read.problem);
    } catch {
      setProblem(BLOCKED);
    }
  }, []);

  /** Reads again first, so another tab's notes are not lost. */
  const write = useCallback((change: (s: NoteStore) => NoteStore): boolean => {
    try {
      const raw = window.localStorage.getItem(NOTES_KEY);
      const read = readStore(raw);
      // Damaged data is copied aside before it is replaced.
      if (read.problem && raw !== null) window.localStorage.setItem(`${NOTES_KEY}-damaged`, raw);
      const next = change(read.store);
      window.localStorage.setItem(NOTES_KEY, JSON.stringify(next));
      setStore(next);
      setProblem(read.problem && `${read.problem} A copy of the old data was kept in this browser.`);
      return true;
    } catch {
      setProblem(BLOCKED);
      return false;
    }
  }, []);

  return {
    notes: notesFor(store, tenantId),
    problem,
    save: (caseId: string, note: ReviewNote | null) => write((s) => setNote(s, tenantId, caseId, note)),
    exportText: () => exportNotes(store, tenantId),
    importText(text: string): string {
      let message = "";
      const ok = write((s) => {
        const result = importNotes(s, tenantId, text);
        message = result.ok ? `${result.added} notes imported, ${result.kept} newer notes of yours kept.` : result.error;
        return result.ok ? result.store : s;
      });
      return ok ? message : BLOCKED;
    },
  };
}

export type ReviewNotes = ReturnType<typeof useReviewNotes>;

export function NotesTools({ notes, tenantId }: { notes: ReviewNotes; tenantId: string }) {
  const [message, setMessage] = useState<string | null>(null);
  const count = Object.keys(notes.notes).length;

  function download() {
    const url = URL.createObjectURL(new Blob([notes.exportText()], { type: "application/json" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = `memory-lab-notes-${tenantId}.json`;
    a.click();
    // Some browsers cancel the download if the address is released at once.
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  return (
    <div className="space-y-2 text-sm">
      <p className="text-ink-secondary">
        Review notes are stored only in this browser. They never change the evaluation files. {count} saved for this client.
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" className={buttonClass} onClick={download} disabled={count === 0}>
          <Download size={14} aria-hidden /> Export notes
        </button>
        {count === 0 && <span className="text-ink-muted">Nothing to export yet.</span>}
        <label className={`${buttonClass} cursor-pointer focus-within:ring-2 focus-within:ring-primary`}>
          <Upload size={14} aria-hidden /> Import notes
          <input
            type="file" accept=".json" className="sr-only"
            onChange={async (e) => {
              const input = e.target;
              const file = input.files?.[0];
              if (!file) return;
              try {
                setMessage(file.size > MAX_NOTES_FILE ? "That file is too large to be a notes file." : notes.importText(await file.text()));
              } catch {
                setMessage("That file could not be read.");
              }
              input.value = "";
            }}
          />
        </label>
      </div>
      {message && <p role="status" className="text-ink">{message}</p>}
      {notes.problem && <Note tone="warn">{notes.problem}</Note>}
    </div>
  );
}

export function NoteEditor({ caseId, notes }: { caseId: string; notes: ReviewNotes }) {
  const saved = Object.hasOwn(notes.notes, caseId) ? notes.notes[caseId] : null;
  const [verdict, setVerdict] = useState<Verdict>(saved?.verdict ?? "unsure");
  const [text, setText] = useState(saved?.text ?? "");
  return (
    <form
      className="space-y-2 text-sm"
      onSubmit={(e) => { e.preventDefault(); notes.save(caseId, { verdict, text, updatedAt: new Date().toISOString() }); }}
    >
      <p className="text-ink-secondary">Stored only in this browser. It never changes the evaluation files or the grades above.</p>
      <fieldset className="flex flex-wrap gap-4">
        <legend className="mb-1 font-medium text-ink">Do you agree with the automated grade?</legend>
        {(Object.keys(VERDICTS) as Verdict[]).map((v) => (
          <label key={v} className="flex items-center gap-1.5">
            <input type="radio" name="verdict" value={v} checked={verdict === v} onChange={() => setVerdict(v)} />
            {VERDICTS[v]}
          </label>
        ))}
      </fieldset>
      <label className="flex flex-col gap-1 font-medium text-ink">
        Note
        <textarea value={text} onChange={(e) => setText(e.target.value)} maxLength={MAX_NOTE_CHARS} rows={4} className={`${inputClass} font-normal`} />
      </label>
      <div className="flex flex-wrap items-center gap-2">
        <button type="submit" className={buttonClass}>Save note</button>
        {saved && (
          <button type="button" className={buttonClass} onClick={() => notes.save(caseId, null)}>Delete note</button>
        )}
        <span className="text-ink-muted">{text.length} of {MAX_NOTE_CHARS} characters</span>
        {saved && <span role="status" className="text-ink-muted">Saved {saved.updatedAt.slice(0, 10)}: {VERDICTS[saved.verdict]}</span>}
      </div>
      {notes.problem && <Note tone="warn">{notes.problem}</Note>}
    </form>
  );
}
