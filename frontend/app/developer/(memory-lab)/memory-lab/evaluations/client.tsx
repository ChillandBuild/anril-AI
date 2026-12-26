"use client";
// Evaluation Explorer: the conversations of one run, filtered from the address, with one opened at a time.
import { useState } from "react";
import { X } from "lucide-react";
import type { EvalCase, EvalRun, Metric } from "@/lib/memory-lab/contract";
import {
  CASE_FILTER_KEYS, RUN_FILTERS, UNNAMED_STAGE, attributionOf, filterCases, filterRuns, parseFilters,
  reviewersDisagree, runFilterOptions, worstSeverity, type CaseFilters,
} from "@/lib/memory-lab/eval-filter";
import { configLabel,
  CATEGORY_LABEL, CHAT_SOURCE_LABEL, ENGINE_LABEL, GRADE_LABEL, LANGUAGE_LABEL, PROVENANCE_LABEL, SEVERITY_LABEL, STAGE_LABEL,
  problemLabel,
} from "@/lib/memory-lab/labels";
import { runMetrics } from "@/lib/memory-lab/metrics";
import { modelLabel } from "@/lib/memory-lab/registry";
import { LabShell, useLabNav, type LabView } from "../_ui/shell";
import {
  ChatSourceBadge, ConfidenceBadge, Facts, GradeBadge, Note, Panel, ProvenanceBadge, SelectField, SeverityBadge, buttonClass,
} from "../_ui/ui";
import { NotesTools, useReviewNotes } from "./annotations";
import { CaseDetail, DisagreeBadge } from "./case-detail";
import { ImportPanel, type Imported } from "./import-panel";

const withAll = (rows: [string, string][]) =>
  [{ value: "", label: "All" }, ...rows.map(([value, label]) => ({ value, label }))];

function RunFacts({ run, client }: { run: EvalRun; client: string }) {
  return (
    <Panel title={run.name} action={<ProvenanceBadge provenance={run.provenance} />}>
      <div className="grid gap-x-8 gap-y-1.5 lg:grid-cols-2">
        <Facts rows={[
          ["Client", client],
          ["Engine", ENGINE_LABEL[run.engine]],
          ["Dataset", run.dataset],
          ["Writer mode", run.configuration.writerMode],
          ["Extraction timing", run.configuration.extractionTiming],
          ...Object.entries(run.configuration).filter(([k]) => k !== "writerMode" && k !== "extractionTiming").map(([k, v]): [string, string] => [configLabel(k), v]),
        ]} />
        <Facts rows={[
          ["Writer model", modelLabel(run.writerModel)],
          ["Reply model", modelLabel(run.replyModel)],
          ["Scoring", run.scoring],
          ["Status", run.statusReason ? `${run.status}: ${run.statusReason}` : run.status],
          ["Source file", run.source.path],
        ]} />
      </div>
    </Panel>
  );
}

function RunPicker({ view }: { view: LabView }) {
  const nav = useLabNav(view.params);
  const shown = filterRuns(view.data.runs, view.params);
  return (
    <details className="rounded-card border border-border bg-white p-4 text-sm shadow-sm">
      <summary className="cursor-pointer font-medium text-ink">Find another test run ({view.data.runs.length})</summary>
      <div className="mt-3 grid gap-3 sm:grid-cols-3 lg:grid-cols-5">
        {RUN_FILTERS.map((f) => (
          <SelectField
            key={f.param} label={f.label} value={view.params[f.param] ?? ""}
            onChange={(v) => nav.set({ [f.param]: v || null })}
            options={[{ value: "", label: "All" }, ...runFilterOptions(view.data.runs, f)]}
          />
        ))}
      </div>
      <p className="mt-2 text-ink-muted">{shown.length} of {view.data.runs.length} runs shown.</p>
      {shown.length === 0 && (
        <button type="button" className={buttonClass} onClick={() => nav.set(Object.fromEntries(RUN_FILTERS.map((f) => [f.param, null])))}>
          Clear run filters
        </button>
      )}
      <ul className="mt-2 max-h-64 space-y-1 overflow-y-auto">
        {shown.map((r) => (
          <li key={r.id}>
            <button
              type="button" aria-current={r.id === view.run?.id ? "true" : undefined}
              onClick={() => nav.set({ run: r.id, case: null, message: null, stage: null, metric: null })}
              className={`flex w-full flex-wrap items-center gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-surface-mid ${r.id === view.run?.id ? "bg-surface-mid font-semibold" : ""}`}
            >
              <span className="min-w-0 break-words">{r.name}</span>
              <ProvenanceBadge provenance={r.provenance} />
              {r.id === view.run?.id && <span className="text-ink-muted">(shown)</span>}
            </button>
          </li>
        ))}
      </ul>
    </details>
  );
}

function FilterBar({ cases, filters, metrics, shown, params }: {
  cases: EvalCase[]; filters: CaseFilters; metrics: Metric[]; shown: number; params: Record<string, string>;
}) {
  const nav = useLabNav(params);
  const kinds = Array.from(new Set(cases.flatMap((c) => c.problems.map((p) => p.kind))));
  const stages = new Set<string>(cases.map((c) => attributionOf(c)?.stage).filter((s): s is NonNullable<typeof s> => Boolean(s)));
  if (filters.stage && filters.stage !== UNNAMED_STAGE) stages.add(filters.stage);
  const metric = metrics.find((m) => m.id === filters.metric);
  const active = CASE_FILTER_KEYS.some((k) => filters[k]);
  const select = (key: keyof CaseFilters, label: string, rows: [string, string][]) => (
    <SelectField label={label} value={filters[key] ?? ""} onChange={(v) => nav.set({ [key]: v || null })} options={withAll(rows)} />
  );
  return (
    <div className="space-y-2">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-7">
        {select("grade", "Grade", Object.entries(GRADE_LABEL))}
        {select("chatSource", "Chat source", Object.entries(CHAT_SOURCE_LABEL))}
        {select("language", "Language", Object.entries(LANGUAGE_LABEL))}
        {select("category", "Memory category", Object.entries(CATEGORY_LABEL))}
        {select("stage", "First failed step", [
          ...Array.from(stages).map((s): [string, string] => [s, STAGE_LABEL[s as keyof typeof STAGE_LABEL]]),
          [UNNAMED_STAGE, "Failed, step not named"],
        ])}
        {select("severity", "Severity", Object.entries(SEVERITY_LABEL))}
        {select("problem", "Problem", kinds.map((k): [string, string] => [k, problemLabel(k)]))}
      </div>
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span role="status" className="text-ink-secondary">{shown} of {cases.length} shown</span>
        {metric && (
          <button type="button" className={buttonClass} onClick={() => nav.set({ metric: null })}>
            Only those behind: {metric.label} <X size={14} aria-hidden />
            <span className="sr-only">Remove this filter</span>
          </button>
        )}
        <button
          type="button" className={buttonClass} disabled={!active}
          onClick={() => nav.set(Object.fromEntries(CASE_FILTER_KEYS.map((k) => [k, null])))}
        >
          Clear filters
        </button>
        {!active && <span className="text-ink-muted">No filter is on.</span>}
      </div>
      {metric && metric.numerator === null && <Note tone="warn">{metric.label} was not evaluated: {metric.missingReason}</Note>}
    </div>
  );
}

function FirstStep({ c }: { c: EvalCase }) {
  const a = attributionOf(c);
  if (!a) return <span className="text-ink-muted">{c.grade === "passed" ? "None: it passed" : "Not evaluated"}</span>;
  return (
    <span className="flex flex-col items-start gap-1">
      {a.stage ? STAGE_LABEL[a.stage]
        : a.between ? `Between ${STAGE_LABEL[a.between[0]]} and ${STAGE_LABEL[a.between[1]]}`
        : "Step not named"}
      <ConfidenceBadge confidence={a.confidence} />
    </span>
  );
}

const COLUMNS = ["Conversation", "Chat source", "Language", "Grade", "Memories right", "Problems", "First failed step", "Worst severity"];

function CaseTable({ cases, reviewed, onOpen }: { cases: EvalCase[]; reviewed: string[]; onOpen: (id: string) => void }) {
  return (
    <div className="overflow-x-auto rounded-card border border-border bg-white shadow-sm">
      <table className="w-full min-w-[980px] text-left text-sm">
        <thead className="border-b border-border text-xs text-ink-muted">
          <tr>{COLUMNS.map((h) => <th key={h} scope="col" className="px-3 py-2 font-semibold">{h}</th>)}</tr>
        </thead>
        <tbody>
          {cases.map((c) => {
            const worst = worstSeverity(c);
            return (
              <tr key={c.id} onClick={() => onOpen(c.id)} className="cursor-pointer border-b border-border align-top last:border-0 hover:bg-surface-mid">
                <td className="max-w-xs px-3 py-2">
                  <button type="button" className="break-words text-left font-medium text-primary underline-offset-2 hover:underline">
                    {c.title}
                  </button>
                  {reviewed.includes(c.id) && <p className="text-xs text-ink-muted">You left a note</p>}
                </td>
                <td className="px-3 py-2"><ChatSourceBadge source={c.chatSource} /></td>
                <td className="px-3 py-2">{LANGUAGE_LABEL[c.language]}</td>
                <td className="px-3 py-2">
                  <span className="flex flex-col items-start gap-1">
                    <GradeBadge grade={c.grade} />
                    {reviewersDisagree(c) && <DisagreeBadge />}
                  </span>
                </td>
                <td className="px-3 py-2 tabular-nums">
                  {c.correct === null || c.expectedCount === null
                    ? <span className="text-ink-muted">Not evaluated</span> : `${c.correct} of ${c.expectedCount}`}
                </td>
                <td className="px-3 py-2">
                  {c.problems.length > 0
                    ? Array.from(new Set(c.problems.map((p) => problemLabel(p.kind)))).join(", ")
                    : <span className="text-ink-muted">{c.grade === "not_evaluated" ? "Not evaluated" : "None recorded"}</span>}
                </td>
                <td className="px-3 py-2"><FirstStep c={c} /></td>
                <td className="px-3 py-2">
                  {worst ? <SeverityBadge severity={worst} /> : <span className="text-ink-muted">No problem recorded</span>}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function EvaluationsClient({ view }: { view: LabView }) {
  const nav = useLabNav(view.params);
  const notes = useReviewNotes(view.data.tenant.id);
  // An opened file lives only on this screen, so its selected run and case cannot be in the address.
  const [imported, setImported] = useState<Imported | null>(null);
  const [fileRun, setFileRun] = useState<string | null>(null);
  const [fileCase, setFileCase] = useState<string | null>(null);

  const run = imported ? imported.runs.find((r) => r.id === fileRun) ?? imported.runs[0] ?? null : view.run;
  const cases = run ? (imported ? imported.cases : view.data.cases).filter((c) => c.runId === run.id) : [];
  const metrics = !run ? [] : imported ? runMetrics(run, imported.cases, imported.operations) : view.metrics[run.id] ?? [];
  const filters = parseFilters(view.params, cases, metrics);
  const shown = filterCases(cases, filters, metrics);
  const caseId = imported ? fileCase : view.params.case ?? null;
  const open = cases.find((c) => c.id === caseId) ?? null;
  const select = (id: string | null) => (imported ? setFileCase(id) : nav.set({ case: id, message: null }));

  return (
    <LabShell
      view={view} slug="evaluations" showRun={!imported && view.run !== null}
      intro="Every test conversation of one run: what should have been remembered, what was, and where it went wrong."
    >
      <div className="space-y-4">
        {!open && (
          <ImportPanel
            tenant={view.data.tenant} imported={imported}
            onChange={(next) => { setImported(next); setFileRun(null); setFileCase(null); }}
          />
        )}
        {imported && open && <Note tone="warn" title="Opened from your computer, not saved">You are looking at {imported.fileName}, not the stored test runs.</Note>}

        {!run ? (
          <Note>{imported ? "The opened file has no conversations for this client." : `No test runs for ${view.data.tenant.name} yet.`}</Note>
        ) : (
          <>
            {caseId && !open && (
              <Note tone="warn" title="That conversation is not in this run">
                <button type="button" className={buttonClass} onClick={() => select(null)}>Back to the list</button>
              </Note>
            )}
            {open ? (
              <CaseDetail
                c={open} run={run} tenantId={view.data.tenant.id} imported={Boolean(imported)}
                notes={notes} onClose={() => select(null)}
              />
            ) : (
              <>
                <RunFacts run={run} client={view.data.tenant.name} />
                {!imported && <RunPicker view={view} />}
                {imported && imported.runs.length > 1 && (
                  <SelectField
                    label="Run in the opened file" value={run.id} className="max-w-md"
                    onChange={(id) => { setFileRun(id); setFileCase(null); }}
                    options={imported.runs.map((r) => ({ value: r.id, label: `${r.name} · ${PROVENANCE_LABEL[r.provenance]}` }))}
                  />
                )}
                <FilterBar cases={cases} filters={filters} metrics={metrics} shown={shown.length} params={view.params} />
                {shown.length > 0 ? (
                  <CaseTable cases={shown} reviewed={Object.keys(notes.notes)} onOpen={select} />
                ) : (
                  <Note>{cases.length === 0 ? "This run lists no conversations for this client." : "No conversation matches these filters."}</Note>
                )}
                <Panel title="Your review notes"><NotesTools notes={notes} tenantId={view.data.tenant.id} /></Panel>
              </>
            )}
          </>
        )}
      </div>
    </LabShell>
  );
}
