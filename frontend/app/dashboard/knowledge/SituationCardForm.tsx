"use client";

import { useState } from "react";
import { Loader2 } from "lucide-react";
import { cn } from "@/lib/utils";
import { BusinessLineSelect } from "@/components/BusinessLineSelect";
import type { BusinessLine } from "@/lib/businessLinesApi";
import { MAX_DO, MAX_WHEN } from "./situationsParse";

export interface CardValues {
  when: string;
  do: string;
  business_line_id: string | null;
}

interface Props {
  initial: CardValues;
  submitLabel: string;
  /** Businesses on one number: the picker only shows when this is true. */
  showLines: boolean;
  lines: BusinessLine[];
  linesEnabled: boolean;
  /** Throw to show the server's message under the form. */
  onSubmit: (values: CardValues) => Promise<void>;
  onCancel: () => void;
}

export function Counter({ value, max, over }: { value: number; max: number; over: boolean }) {
  return (
    <span className={cn("font-body text-[11px]", over ? "font-semibold text-danger" : "text-on-surface-muted")}>
      {value} / {max}
    </span>
  );
}

/** One WHEN / DO form, used for both Add situation and Edit. */
export default function SituationCardForm({ initial, submitLabel, showLines, lines, linesEnabled, onSubmit, onCancel }: Props) {
  const [when, setWhen] = useState(initial.when);
  const [doText, setDoText] = useState(initial.do);
  const [lineId, setLineId] = useState<string | null>(initial.business_line_id);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const whenLen = when.trim().length;
  const doLen = doText.trim().length;
  // An older card may already be over a limit: only a field the person changed is held to it (the server does the same).
  const whenOver = whenLen > MAX_WHEN && when.trim() !== initial.when;
  const doOver = doLen > MAX_DO && doText.trim() !== initial.do;
  const invalid = whenLen === 0 || doLen === 0 || whenOver || doOver;

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || invalid) return;
    setBusy(true);
    setError(null);
    try {
      await onSubmit({ when: when.trim(), do: doText.trim(), business_line_id: lineId });
    } catch (e) {
      setError(e instanceof Error && e.message ? e.message : "Could not save this situation. Please try again.");
      setBusy(false);
    }
  }

  const field =
    "mt-1 w-full resize-y rounded-xl border border-surface-mid bg-white px-3 py-2 font-body text-sm text-on-surface focus:outline-none focus:ring-2 focus:ring-primary/20";

  return (
    <form onSubmit={submit} className="space-y-3 rounded-2xl border border-primary/25 bg-primary/[0.03] p-4">
      <div>
        <div className="flex items-baseline justify-between gap-2">
          <label htmlFor="situation-when" className="font-label text-xs font-bold text-on-surface">WHEN (the customer&rsquo;s situation)</label>
          <Counter value={whenLen} max={MAX_WHEN} over={whenOver} />
        </div>
        <textarea
          id="situation-when"
          value={when}
          onChange={(e) => setWhen(e.target.value)}
          rows={2}
          placeholder="The customer asks for a discount"
          className={field}
          autoFocus
        />
      </div>
      <div>
        <div className="flex items-baseline justify-between gap-2">
          <label htmlFor="situation-do" className="font-label text-xs font-bold text-on-surface">DO (what Anril says or does)</label>
          <Counter value={doLen} max={MAX_DO} over={doOver} />
        </div>
        <textarea
          id="situation-do"
          value={doText}
          onChange={(e) => setDoText(e.target.value)}
          rows={4}
          placeholder="Say prices are fixed, then offer this month's offer."
          className={field}
        />
      </div>
      {showLines && (
        <div className="flex items-center gap-2">
          <span className="font-label text-xs font-semibold text-on-surface-muted">Business:</span>
          <BusinessLineSelect value={lineId} onChange={setLineId} lines={lines} enabled={linesEnabled} disabled={busy} aria-label="Business for this situation" />
        </div>
      )}
      {error && <p role="alert" className="font-body text-xs font-semibold text-danger">{error}</p>}
      <div className="flex flex-wrap gap-2">
        <button
          type="submit"
          disabled={busy || invalid}
          className="btn-primary inline-flex min-h-9 items-center gap-1.5 disabled:opacity-50"
        >
          {busy && <Loader2 size={13} className="animate-spin" aria-hidden />} {submitLabel}
        </button>
        <button type="button" onClick={onCancel} disabled={busy} className="btn-secondary min-h-9">Cancel</button>
      </div>
    </form>
  );
}
