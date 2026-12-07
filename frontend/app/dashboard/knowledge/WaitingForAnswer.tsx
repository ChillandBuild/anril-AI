"use client";

import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { Loader2 } from "lucide-react";
import { aiSetupApi, sameQuestion, timesLabel, type CouldntAnswerRow } from "@/lib/aiSetupApi";
import { Counter } from "./SituationCardForm";
import { MAX_DO, MAX_WHEN, WHEN_CLIPPED_NOTE, clipWhen } from "./situationsParse";

function Row({ row, canEdit, onSaved }: { row: CouldntAnswerRow; canEdit: boolean; onSaved: () => void }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save() {
    const clean = text.trim();
    if (!clean || busy) return;
    setBusy(true);
    setError(null);
    try {
      await aiSetupApi.answer(row.question, clean);
      toast.success("Saved as a situation. Anril will use it from the next reply.");
      onSaved();
    } catch (e) {
      setError(e instanceof Error && e.message ? e.message : "Could not save. Please try again.");
      setBusy(false);
    }
  }

  return (
    <li className="rounded-xl border border-surface-mid bg-white p-3">
      <p className="break-words font-body text-sm font-semibold text-on-surface">{row.question}</p>
      <p className="mt-0.5 flex flex-wrap items-baseline justify-between gap-2 font-body text-[11px] text-on-surface-muted">
        <span>
          {timesLabel(row.count)}
          {clipWhen(row.question).length < row.question.trim().length ? ` · ${WHEN_CLIPPED_NOTE}` : ""}
        </span>
        <Counter value={clipWhen(row.question).length} max={MAX_WHEN} over={false} />
      </p>
      {canEdit && (
        <div className="mt-2 flex flex-col gap-2 sm:flex-row sm:items-start">
          <textarea
            value={text}
            onChange={(e) => setText(e.target.value)}
            rows={2}
            maxLength={MAX_DO}
            aria-label={`Your answer to: ${row.question}`}
            placeholder="Write what Anril should say or do"
            className="min-w-0 flex-1 resize-y rounded-lg border border-surface-mid bg-white px-3 py-2 font-body text-xs text-on-surface focus:outline-none focus:ring-2 focus:ring-primary/20"
          />
          <button
            type="button"
            onClick={() => void save()}
            disabled={busy || !text.trim()}
            className="btn-primary inline-flex min-h-9 items-center justify-center gap-1.5 disabled:opacity-50"
          >
            {busy && <Loader2 size={13} className="animate-spin" aria-hidden />} Save
          </button>
        </div>
      )}
      {error && <p role="alert" className="mt-1.5 font-body text-xs text-danger">{error}</p>}
    </li>
  );
}

/** "Waiting for your answer": what customers asked that Anril could not answer. */
export default function WaitingForAnswer({
  canEdit,
  skipQuestion,
  onSaved,
}: {
  canEdit: boolean;
  /** A question already shown in the answer form above; leave it out of the list. */
  skipQuestion?: string;
  /** A card was created from an answer: reload the card list. */
  onSaved: () => void;
}) {
  const [rows, setRows] = useState<CouldntAnswerRow[] | null>(null);
  const [failed, setFailed] = useState(false);

  const load = useCallback(async () => {
    try {
      const res = await aiSetupApi.couldntAnswer("30d");
      setRows(res.questions);
      setFailed(false);
    } catch {
      setFailed(true);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const shown = (rows ?? []).filter((r) => !skipQuestion || !sameQuestion(r.question, skipQuestion));

  return (
    <section className="rounded-2xl border border-surface-mid bg-surface p-4 shadow-sm sm:p-5" aria-labelledby="waiting-title">
      <h2 id="waiting-title" className="font-display text-base font-bold text-on-surface">Waiting for your answer</h2>
      <p className="mt-0.5 font-body text-xs text-on-surface-muted">
        Questions from the last 30 days that Anril could not answer. Each answer you save becomes a situation card.
      </p>
      <div className="mt-3">
        {rows === null && !failed && <div className="h-16 animate-pulse rounded-xl bg-surface-low" />}
        {failed && (
          <p role="alert" className="font-body text-xs text-danger">
            Could not load the questions.{" "}
            <button type="button" onClick={() => void load()} className="font-semibold underline">Try again</button>
          </p>
        )}
        {rows !== null && shown.length === 0 && (
          <p className="font-body text-xs text-on-surface-muted">Nothing is waiting for an answer.</p>
        )}
        {shown.length > 0 && (
          <ul className="flex flex-col gap-2">
            {shown.slice(0, 10).map((row) => (
              <Row
                key={row.question}
                row={row}
                canEdit={canEdit}
                onSaved={() => {
                  void load();
                  onSaved();
                }}
              />
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
