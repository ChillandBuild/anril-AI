"use client";
import { useState } from "react";
import { Bug, X } from "lucide-react";
import { Select } from "@/components/ui/Select";
import { operatorFetch } from "@/lib/operator";

const NOTE_MAX = 2000; // same limit as the server

interface ReportDialogProps {
  title: string;
  question: string;
  placeholder: string;
  /** Where the report goes, and what is sent beside the note. */
  path: string;
  body: Record<string, string>;
  /** "Report wrong reply" only: which reply it is about. Sent as message_id. */
  replies?: { value: string; text: string; label: string }[];
  onClose: () => void;
}

/** Files a report for the developers. Used by "Report a problem" and "Report wrong reply". */
export function ReportDialog({ title, question, placeholder, path, body, replies, onClose }: ReportDialogProps) {
  const [note, setNote] = useState("");
  const [reply, setReply] = useState(replies?.[0]?.value ?? "");
  const [state, setState] = useState<"idle" | "sending" | "sent">("idle");
  const [error, setError] = useState<string | null>(null);

  async function send() {
    if (!note.trim()) {
      setError("Write what went wrong first.");
      return;
    }
    setState("sending");
    setError(null);
    try {
      await operatorFetch(path, { method: "POST", body: JSON.stringify({ ...body, note, ...(replies ? { message_id: reply } : {}) }) });
      setState("sent");
    } catch (e) {
      setError(`Not sent: ${e instanceof Error ? e.message : "something went wrong"}. Your text is still here.`);
      setState("idle");
    }
  }

  return (
    <div
      tabIndex={-1} // a click beside the box keeps the focus in here, so Escape still works
      className="fixed inset-0 z-dialog flex items-center justify-center bg-black/40 p-4 focus:outline-none"
      onKeyDown={(e) => {
        if (e.key !== "Escape") return;
        e.stopPropagation(); // the drawer behind also closes on Escape
        if (!e.defaultPrevented && state !== "sending") onClose();
      }}
    >
      <div role="dialog" aria-modal="true" aria-labelledby="report-title" className="max-h-[85dvh] w-full max-w-md overflow-y-auto rounded-card bg-white p-6 shadow-xl">
        <div className="mb-4 flex items-center justify-between gap-3">
          <h3 id="report-title" className="flex items-center gap-2 text-lg font-bold text-ink">
            <Bug size={18} className="text-primary" aria-hidden /> {title}
          </h3>
          <button type="button" onClick={onClose} disabled={state === "sending"} aria-label="Close" className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full text-ink-muted hover:bg-surface-mid hover:text-ink">
            <X size={18} aria-hidden />
          </button>
        </div>

        {state === "sent" ? (
          <>
            <p role="status" className="text-sm text-ink-secondary">Sent to the developers.</p>
            <button type="button" autoFocus onClick={onClose} className="mt-5 w-full rounded-xl bg-primary px-4 py-2.5 text-sm font-medium text-white hover:bg-primary-dark">
              Done
            </button>
          </>
        ) : (
          <>
            {replies && (
              <div className="mb-4">
                <label htmlFor="report-reply" className="mb-1 block text-sm font-semibold text-ink">Which reply?</label>
                <Select id="report-reply" value={reply} onChange={setReply} disabled={state === "sending"} options={replies} className="w-full" />
              </div>
            )}
            <label htmlFor="report-note" className="mb-1 block text-sm font-semibold text-ink">{question}</label>
            <textarea
              id="report-note"
              autoFocus
              rows={4}
              maxLength={NOTE_MAX}
              value={note}
              disabled={state === "sending"}
              onChange={(e) => { setNote(e.target.value); setError(null); }}
              placeholder={placeholder}
              className="w-full rounded-xl border border-border px-3 py-2 text-sm focus:border-primary focus:outline-none focus:ring-2 focus:ring-primary/20"
            />
            <p className="mt-1 text-xs text-ink-muted">
              Developers read this. Phone numbers and emails are hidden{replies ? ", and the chat itself is not sent" : ""}. Leave out customer names.
            </p>
            {error && <p role="alert" className="mt-2 text-sm text-danger">{error}</p>}
            <div className="mt-4 flex gap-3">
              <button type="button" onClick={onClose} disabled={state === "sending"} className="flex-1 rounded-xl border border-border px-4 py-2.5 text-sm text-ink-secondary hover:bg-surface-mid">
                Cancel
              </button>
              <button type="button" onClick={send} disabled={state === "sending"} className="flex-1 rounded-xl bg-primary px-4 py-2.5 text-sm font-medium text-white hover:bg-primary-dark disabled:opacity-60">
                {state === "sending" ? "Sending…" : "Send report"}
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
