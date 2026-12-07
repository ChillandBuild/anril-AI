"use client";

import { useMemo, useState } from "react";
import { toast } from "sonner";
import { AlertTriangle, Loader2, X } from "lucide-react";
import { api, type SituationProblem } from "@/lib/api";
import { BusinessLineSelect } from "@/components/BusinessLineSelect";
import type { BusinessLine } from "@/lib/businessLinesApi";
import { parsePaste, pasteWarning, previewLine, remainingText } from "./situationsParse";

/**
 * Paste many WHEN:/DO: blocks. The count updates as you type (a browser copy of the parser);
 * Save sends the text to the server, which parses it again and saves the good blocks.
 */
export default function SituationPasteModal({
  showLines,
  lines,
  linesEnabled,
  savedChars,
  onClose,
  onSaved,
}: {
  showLines: boolean;
  lines: BusinessLine[];
  linesEnabled: boolean;
  /** total_chars of the cards already saved (the Situations list response). */
  savedChars: number;
  onClose: () => void;
  /** Called after a save; the modal stays open when some blocks had problems. */
  onSaved: () => void;
}) {
  const [text, setText] = useState("");
  const [lineId, setLineId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [serverProblems, setServerProblems] = useState<SituationProblem[] | null>(null);

  const preview = useMemo(() => parsePaste(text), [text]);
  const summary = previewLine(preview);
  const overLimit = pasteWarning(savedChars, preview.cards);
  // After a save, show the server's verdict; before it, the live preview's problems.
  const problems = serverProblems ?? preview.problems;

  async function save() {
    if (busy || preview.cards.length === 0) return;
    setBusy(true);
    setError(null);
    try {
      const res = await api.situations.bulk(text, lineId);
      onSaved();
      if (res.problems.length === 0) {
        toast.success(`${res.saved} ${res.saved === 1 ? "situation" : "situations"} saved.`);
        onClose();
        return;
      }
      toast.success(`${res.saved} saved. ${res.problems.length === 1 ? "One block was" : `${res.problems.length} blocks were`} not saved. ${res.problems.length === 1 ? "It is" : "They are"} still in the box: fix ${res.problems.length === 1 ? "it" : "them"}, then Save again.`);
      // Keep only the blocks that were not saved, so Save again never re-sends the good ones.
      setText(remainingText(text, res.problems));
      setServerProblems(res.problems);
    } catch (e) {
      setError(e instanceof Error && e.message ? e.message : "Could not save. Please try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="fixed inset-0 z-dialog flex items-center justify-center bg-black/50 p-2 backdrop-blur-sm sm:p-4" onClick={busy ? undefined : onClose}>
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Paste many situations"
        className="flex max-h-[92vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border border-surface-mid bg-surface shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-4 border-b border-surface-mid bg-surface-low/50 px-5 py-4">
          <div>
            <h3 className="font-display text-lg font-bold text-on-surface">Paste many situations</h3>
            <p className="mt-0.5 font-body text-xs text-on-surface-muted">
              One block per situation, a blank line between blocks. Start each block with WHEN: and then DO:.
            </p>
          </div>
          <button onClick={onClose} disabled={busy} className="rounded-lg p-1.5 text-on-surface-muted hover:bg-surface-mid hover:text-on-surface" aria-label="Close">
            <X size={18} />
          </button>
        </div>
        <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-5">
          <textarea
            value={text}
            onChange={(e) => {
              setText(e.target.value);
              setServerProblems(null);
            }}
            rows={10}
            aria-label="Pasted situations"
            placeholder={"WHEN: The customer asks for a discount\nDO: Say prices are fixed, then offer this month's offer.\n\nWHEN: The customer asks for a callback\nDO: Ask for a time and hand over to a person."}
            className="w-full resize-y rounded-xl border border-surface-mid bg-white px-3 py-2 font-mono text-xs leading-relaxed text-on-surface focus:outline-none focus:ring-2 focus:ring-primary/20"
          />
          <p aria-live="polite" className="font-label text-xs font-bold text-on-surface">{summary || "Paste your situations above."}</p>
          {overLimit && (
            <p role="status" className="flex items-start gap-1.5 rounded-xl border border-amber-200 bg-amber-50 p-3 font-body text-xs text-amber-900">
              <AlertTriangle size={12} className="mt-0.5 shrink-0" aria-hidden /> {overLimit}
            </p>
          )}
          {problems.length > 0 && (
            <ul className="space-y-2">
              {problems.map((p, i) => (
                <li key={`${p.block}-${i}`} className="rounded-xl border border-red-200 bg-red-50 p-3">
                  <p className="flex items-center gap-1.5 font-label text-xs font-bold text-red-800">
                    <AlertTriangle size={12} aria-hidden /> {p.block ? `Block ${p.block}: ` : ""}{p.error}
                  </p>
                  <p className="mt-1 line-clamp-3 whitespace-pre-wrap break-words font-mono text-[11px] text-red-900/80">{p.text}</p>
                </li>
              ))}
            </ul>
          )}
          {showLines && (
            <div className="flex items-center gap-2">
              <span className="font-label text-xs font-semibold text-on-surface-muted">Business:</span>
              <BusinessLineSelect value={lineId} onChange={setLineId} lines={lines} enabled={linesEnabled} disabled={busy} aria-label="Business for these situations" />
            </div>
          )}
          {error && <p role="alert" className="font-body text-xs font-semibold text-danger">{error}</p>}
        </div>
        <div className="flex flex-wrap justify-end gap-2 border-t border-surface-mid bg-surface-low/50 px-5 py-3">
          <button type="button" onClick={onClose} disabled={busy} className="btn-secondary min-h-9">Cancel</button>
          <button
            type="button"
            onClick={() => void save()}
            disabled={busy || preview.cards.length === 0}
            className="btn-primary inline-flex min-h-9 items-center gap-1.5 disabled:opacity-50"
          >
            {busy && <Loader2 size={13} className="animate-spin" aria-hidden />}
            {preview.cards.length > 0 ? `Save ${preview.cards.length} ${preview.cards.length === 1 ? "card" : "cards"}` : "Save"}
          </button>
        </div>
      </div>
    </div>
  );
}
