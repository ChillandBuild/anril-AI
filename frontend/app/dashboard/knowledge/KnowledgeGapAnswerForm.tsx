"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { ArrowRight, BookOpen, Loader2 } from "lucide-react";
import { aiSetupApi } from "@/lib/aiSetupApi";
import { Counter } from "./SituationCardForm";
import { MAX_DO, MAX_WHEN, WHEN_CLIPPED_NOTE, clipWhen } from "./situationsParse";

interface KnowledgeGapAnswerFormProps {
  question: string;
  canManage: boolean;
  /** Called after the answer is saved, so the page can reload its lists. */
  onSaved: () => Promise<void> | void;
}

/**
 * "Add the missing answer" for one customer question (from a handover or Test Anril).
 * Saving goes through the Couldn't-answer endpoint: it creates the Situation card with the
 * question as WHEN and marks the matching handovers as answered.
 */
export default function KnowledgeGapAnswerForm({ question, canManage, onSaved }: KnowledgeGapAnswerFormProps) {
  const [answer, setAnswer] = useState("");
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const answerRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    if (!saved) answerRef.current?.focus();
  }, [saved]);

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const clean = answer.trim();
    if (!canManage || !clean || saving) return;
    setSaving(true);
    setError(null);
    try {
      await aiSetupApi.answer(question.trim(), clean);
      setSaved(true);
      try {
        await onSaved();
      } catch {
        // The card is saved; the list refreshes on the next visit.
      }
    } catch (cause) {
      setError(cause instanceof Error && cause.message ? cause.message : "Could not add this answer. Please try again.");
    } finally {
      setSaving(false);
    }
  }

  const retestHref = `/dashboard/brain?section=test&question=${encodeURIComponent(question)}`;

  return (
    <section className="rounded-2xl border border-primary/25 bg-primary/[0.03] p-4 shadow-sm sm:p-5" aria-labelledby="knowledge-gap-title">
      <div className="flex items-start gap-3">
        <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-primary/10 text-primary">
          <BookOpen size={19} aria-hidden />
        </div>
        <div className="min-w-0 flex-1">
          <h2 id="knowledge-gap-title" className="font-display text-base font-bold text-on-surface">Add the missing answer</h2>
          <p className="mt-1 font-body text-xs text-on-surface-muted">
            Saved as a situation card with this question as the WHEN. Anril uses it from the next reply, and you can change or delete it below.
          </p>
        </div>
      </div>

      <div className="mt-4 rounded-xl border border-surface-mid bg-white p-3">
        <p className="font-label text-[11px] font-bold uppercase tracking-wide text-on-surface-muted">Customer question</p>
        <p className="mt-1 break-words font-body text-sm text-on-surface">{question}</p>
        <p className="mt-1 flex flex-wrap items-baseline justify-between gap-2 font-body text-[11px] text-on-surface-muted">
          <span>{clipWhen(question).length < question.trim().length ? WHEN_CLIPPED_NOTE : ""}</span>
          <Counter value={clipWhen(question).length} max={MAX_WHEN} over={false} />
        </p>
      </div>

      {saved ? (
        <div className="mt-4 rounded-xl border border-emerald-200 bg-emerald-50/60 p-4">
          <p className="font-display text-sm font-bold text-emerald-800">Answer saved. Anril will use it from the next reply.</p>
          <div className="mt-3 flex flex-wrap gap-2">
            <Link href={retestHref} className="inline-flex min-h-9 items-center gap-1.5 rounded-lg bg-primary px-3 font-label text-xs font-bold text-white hover:bg-primary/90">
              Return to Test Anril <ArrowRight size={13} aria-hidden />
            </Link>
          </div>
        </div>
      ) : (
        <form className="mt-4" onSubmit={submit}>
          <label htmlFor="knowledge-gap-answer" className="font-label text-xs font-bold text-on-surface">Answer (DO)</label>
          <textarea
            ref={answerRef}
            id="knowledge-gap-answer"
            value={answer}
            onChange={(event) => setAnswer(event.target.value)}
            rows={5}
            maxLength={MAX_DO}
            disabled={!canManage || saving}
            placeholder="Write the answer Anril should give"
            className="mt-1.5 w-full resize-y rounded-xl border border-surface-mid bg-white px-3 py-2 font-body text-sm text-on-surface focus:outline-none focus:ring-2 focus:ring-primary/20 disabled:cursor-not-allowed disabled:bg-surface-mid disabled:opacity-60"
          />
          <p className="mt-1 text-right font-body text-[11px] text-on-surface-muted">{answer.length} / {MAX_DO}</p>
          {!canManage && <p className="mt-1 font-body text-xs text-on-surface-muted">You need knowledge management access to add an answer.</p>}
          {error && <p role="alert" className="mt-2 font-body text-xs text-danger">{error}</p>}
          <button
            type="submit"
            disabled={!canManage || !answer.trim() || saving}
            className="mt-3 inline-flex min-h-10 items-center gap-2 rounded-xl bg-primary px-4 font-label text-sm font-bold text-white hover:bg-primary/90 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {saving ? <Loader2 size={15} className="animate-spin" aria-hidden /> : <BookOpen size={15} aria-hidden />}
            {saving ? "Saving…" : "Save answer"}
          </button>
        </form>
      )}
    </section>
  );
}
