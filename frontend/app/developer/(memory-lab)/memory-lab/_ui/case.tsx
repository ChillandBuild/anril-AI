"use client";
// Pieces shared by the pages that look at one conversation: the picker, the failure summary and a memory.
import Link from "next/link";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { stagesFor } from "@/lib/memory-lab/attribution";
import type { EvalCase, MemoryChangeAction, MemoryRecord, MemoryStatus, StageId } from "@/lib/memory-lab/contract";
import { CATEGORY_LABEL, GRADE_LABEL, LANGUAGE_LABEL, STAGE_LABEL, problemLabel } from "@/lib/memory-lab/labels";
import { labHref, type LabSlug } from "../sections";
import type { LabView } from "./shell";
import { Badge, ConfidenceBadge, GradeBadge, SelectField, SeverityBadge, buttonClass } from "./ui";

/** The conversation in the address, or the first one that went wrong. */
export function selectedCase(view: LabView): EvalCase | null {
  const cases = view.data.cases.filter((c) => c.runId === view.run?.id);
  const readable = cases.filter((c) => c.messages !== null);
  return cases.find((c) => c.id === view.params.case)
    ?? readable.find((c) => c.grade === "failed") ?? readable[0] ?? cases[0] ?? null;
}

export function CasePicker({ view, current, onPick }: { view: LabView; current: EvalCase; onPick: (id: string) => void }) {
  const cases = view.data.cases.filter((c) => c.runId === view.run?.id);
  const at = cases.findIndex((c) => c.id === current.id);
  return (
    <div className="flex flex-wrap items-end gap-2">
      <SelectField
        label={`Conversation ${at + 1} of ${cases.length}`} value={current.id} onChange={onPick} className="w-full sm:w-96"
        options={cases.map((c) => ({ value: c.id, label: `${GRADE_LABEL[c.grade]}: ${c.title} (${LANGUAGE_LABEL[c.language]})` }))}
      />
      <button type="button" className={buttonClass} disabled={at <= 0} onClick={() => onPick(cases[at - 1].id)}>
        <ChevronLeft size={16} aria-hidden /> Previous
      </button>
      <button type="button" className={buttonClass} disabled={at >= cases.length - 1} onClick={() => onPick(cases[at + 1].id)}>
        Next <ChevronRight size={16} aria-hidden />
      </button>
      <GradeBadge grade={current.grade} />
    </div>
  );
}

export function CaseLinks({ c, messageId, skip }: { c: EvalCase; messageId?: string; skip: LabSlug }) {
  const all: [LabSlug, string][] = [["replay", "Replay"], ["traces", "Pipeline steps"], ["inspector", "Memories"], ["evaluations", "Grading"]];
  return (
    <p className="flex flex-wrap gap-x-4 gap-y-1 text-sm">
      {all.filter(([s]) => s !== skip).map(([slug, label]) => (
        <Link key={slug} className="font-medium text-primary underline-offset-2 hover:underline"
          href={labHref(slug, { tenant: c.scope.tenantId, run: c.runId, case: c.id, message: slug === "evaluations" ? undefined : messageId })}>
          {label}
        </Link>
      ))}
    </p>
  );
}

const names = (stages: StageId[]) => stages.map((s) => STAGE_LABEL[s]).join(", ");

/** The cause first, its consequences after it, so a wrong reply is not blamed for an earlier step. */
export function FailureSummary({ c, onStage }: { c: EvalCase; onStage?: (s: StageId) => void }) {
  const a = c.attribution;
  if (!a) {
    return (
      <p className="text-sm text-ink-secondary">
        {c.grade === "passed" ? "Nothing went wrong in this conversation." : "This conversation was not graded, so there is no failure to explain."}
      </p>
    );
  }
  const where = a.stage ? STAGE_LABEL[a.stage] : a.between ? `Between ${STAGE_LABEL[a.between[0]]} and ${STAGE_LABEL[a.between[1]]}` : "Not known";
  return (
    <div data-testid="failure-summary" className="space-y-2 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-ink-secondary">First went wrong at</span>
        {a.stage && onStage && stagesFor(c.engine).includes(a.stage)
          ? <button type="button" onClick={() => onStage(a.stage!)} className="font-semibold text-primary underline underline-offset-2">{where}</button>
          : <span className="font-semibold text-ink">{where}</span>}
        <ConfidenceBadge confidence={a.confidence} />
      </div>
      <p className="text-ink">{a.explanation}</p>
      {a.downstream.length > 0 && (
        <p className="text-ink-secondary">Went wrong afterwards because of it, not separate causes: {names(a.downstream)}.</p>
      )}
      {c.problems.length > 0 && (
        <ul className="space-y-1">
          {c.problems.map((p, i) => (
            <li key={i} className="flex flex-wrap items-center gap-2"><SeverityBadge severity={p.severity} /><span><b className="font-medium">{problemLabel(p.kind)}:</b> {p.text}</span></li>
          ))}
        </ul>
      )}
      {a.evidence.length > 0 && (
        <details><summary className="cursor-pointer text-ink-secondary">What this is based on</summary>
          <ul className="mt-1 list-disc pl-5 text-ink-secondary">{a.evidence.map((e, i) => <li key={i}>{e}</li>)}</ul>
        </details>
      )}
    </div>
  );
}

export const MEMORY_STATUS: Record<MemoryStatus, { label: string; tone: string }> = {
  active: { label: "In use", tone: "bg-emerald-50 text-emerald-800 ring-emerald-200" },
  tentative: { label: "Not certain", tone: "bg-amber-50 text-amber-800 ring-amber-200" },
  conflicted: { label: "In conflict", tone: "bg-amber-50 text-amber-800 ring-amber-200" },
  superseded: { label: "Replaced", tone: "bg-slate-50 text-slate-600 ring-slate-200" },
  deleted: { label: "Deleted", tone: "bg-slate-50 text-slate-600 ring-slate-200" },
  rejected: { label: "Refused", tone: "bg-rose-50 text-rose-800 ring-rose-200" },
  proposed: { label: "Proposed only", tone: "bg-sky-50 text-sky-800 ring-sky-200" },
};
export const CHANGE_LABEL: Record<MemoryChangeAction, string> = {
  add: "Saved", update: "Updated", supersede: "Replaced", delete: "Deleted", reject: "Refused", conflict: "Conflict", no_change: "No change",
};

/** `then` is for a snapshot of the past: the record holds today's status, which may not have been true yet. */
export function MemoryLine({ m, extra, then }: { m: MemoryRecord; extra?: React.ReactNode; then?: { status: MemoryRecord["status"] | null } }) {
  const status = then ? then.status : m.status;
  return (
    <div className="space-y-1">
      <p className={`break-words text-sm text-ink ${status === "superseded" || status === "deleted" ? "line-through decoration-slate-400" : ""}`}>{m.text}</p>
      <div className="flex flex-wrap items-center gap-1.5">
        {status && <Badge tone={MEMORY_STATUS[status].tone}>{MEMORY_STATUS[status].label}</Badge>}
        <Badge>{m.category ? CATEGORY_LABEL[m.category] : "No type given"}</Badge>
        {extra}
      </div>
    </div>
  );
}
