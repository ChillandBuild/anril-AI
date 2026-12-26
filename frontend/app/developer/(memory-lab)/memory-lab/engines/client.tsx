"use client";
// Two runs on the same questions, measure by measure and conversation by conversation.
import Link from "next/link";
import { ChevronDown } from "lucide-react";
import { comparable, diffRuns, verdict, type CaseDiff, type DiffKind } from "@/lib/memory-lab/compare";
import type { EvalCase, EvalRun } from "@/lib/memory-lab/contract";
import { ENGINE_LABEL, problemLabel, PROVENANCE_LABEL, STAGE_LABEL } from "@/lib/memory-lab/labels";
import { modelLabel } from "@/lib/memory-lab/registry";
import { demoPair, enginePartner, engineRows, type Side } from "@/lib/memory-lab/scorecard";
import { LabShell, useLabNav, type LabView } from "../_ui/shell";
import { CompareTable } from "../_ui/compare-table";
import {
  buttonClass, ConfidenceBadge, GradeBadge, Note, Panel, ProvenanceBadge, RawText, SelectField, Value,
} from "../_ui/ui";
import { labHref } from "../sections";

const KIND_LABEL: Record<DiffKind, string> = {
  both_correct: "Both correct", only_a: "Only A correct", only_b: "Only B correct", both_incorrect: "Both incorrect",
  different_acceptable: "Different but acceptable", insufficient: "Insufficient evidence",
};
const KINDS = Object.keys(KIND_LABEL) as DiffKind[];

const sideOf = (view: LabView, run: EvalRun): Side => ({
  run, cases: view.data.cases.filter((c) => c.runId === run.id),
  ops: view.data.operations.filter((o) => o.runId === run.id), metrics: view.metrics[run.id] ?? [],
});

export function EnginesClient({ view }: { view: LabView }) {
  const { data, run } = view;
  const nav = useLabNav(view.params);
  const other = view.other && view.other.id !== run?.id ? view.other : null;

  return (
    <LabShell view={view} slug="engines" intro="Compare two runs on the same questions. A winner is named only when the comparison is fair.">
      {run && (
        <div className="space-y-4">
          <Panel>
            <SelectField
              label="Compare with" value={other?.id ?? ""} className="max-w-xl"
              onChange={(id) => nav.set({ other: id || null, diff: null, pair: null })}
              options={[{ value: "", label: "Choose a run" }, ...otherOptions(run, data.runs)]}
            />
            <div className="mt-3 grid gap-3 sm:grid-cols-2">
              <RunFacts side="A" run={run} />
              {other && <RunFacts side="B" run={other} />}
            </div>
          </Panel>
          {other ? <Comparison view={view} a={sideOf(view, run)} b={sideOf(view, other)} /> : <Suggestion view={view} run={run} />}
        </div>
      )}
    </LabShell>
  );
}

function otherOptions(run: EvalRun, runs: EvalRun[]) {
  const rest = runs.filter((r) => r.id !== run.id);
  const label = (r: EvalRun) => `${r.name} · ${PROVENANCE_LABEL[r.provenance]}${r.engine === "legacy" ? " · history" : ""}`;
  return [
    ...rest.filter((r) => comparable(run, r).ok).map((r) => ({ value: r.id, label: label(r) })),
    ...rest.filter((r) => !comparable(run, r).ok).map((r) => ({ value: r.id, label: `${label(r)} · not comparable` })),
  ];
}

function RunFacts({ side, run }: { side: "A" | "B"; run: EvalRun }) {
  return (
    <div className="min-w-0 rounded-lg bg-surface-mid p-3 text-sm">
      <p className="break-words font-semibold text-ink">{side}: {run.name}</p>
      <p className="mt-1 flex flex-wrap items-center gap-2 text-ink-secondary">
        <ProvenanceBadge provenance={run.provenance} />
        <span>{ENGINE_LABEL[run.engine]}</span>
      </p>
      <p className="mt-1 text-xs text-ink-muted">Writer: {modelLabel(run.writerModel)}. Reply: {modelLabel(run.replyModel)}.</p>
    </div>
  );
}

function Suggestion({ view, run }: { view: LabView; run: EvalRun }) {
  const nav = useLabNav(view.params);
  const partner = enginePartner(run, view.data.runs);
  const demo = demoPair(view.data.runs);
  if (partner) {
    return (
      <Note title="Choose a second run">
        <p>{partner.name} used the same questions and scorer on another engine.</p>
        <button type="button" className={`${buttonClass} mt-2`} onClick={() => nav.set({ other: partner.id })}>Compare with {partner.name}</button>
      </Note>
    );
  }
  return (
    <Note tone="warn" title="No matching run on another engine">
      <p>
        A fair engine comparison needs the same questions, the same scorer and two finished runs on different engines.
        {run.provenance === "synthetic_demo" ? " This demo run has no such partner." : " The imported result files have no matched Ninai and Mem0 run for this one."}
      </p>
      {demo ? (
        <p className="mt-2">
          <Link className="font-medium text-primary underline" href={labHref("engines", { tenant: view.data.tenant.id, run: demo.a.id, other: demo.b.id })}>
            Open {demo.a.name} against {demo.b.name}
          </Link>{" "}
          (made-up data that shows how this screen works).
        </p>
      ) : (
        <p className="mt-2">{view.data.tenant.name} has no demo runs. Pick a client at the top to see &quot;Demo A&quot; and &quot;Demo B&quot;.</p>
      )}
    </Note>
  );
}

function Comparison({ view, a, b }: { view: LabView; a: Side; b: Side }) {
  const fair = comparable(a.run, b.run);
  const diffs = diffRuns(a.cases, b.cases);
  const said = verdict(a.run, b.run, diffs).text;
  return (
    <>
      {fair.ok ? <Note title="Result">{said}</Note> : (
          <Note tone="warn" title="Not comparable, shown for reading only">
            <ul className="list-disc pl-5">{fair.reasons.map((r) => <li key={r}>{r}</li>)}</ul>
            <p className="mt-1">No winner is named.</p>
          </Note>
        )}
      <Panel title="Measure by measure" note={fair.ok ? undefined : "Each column is its own run. No differences are worked out."}>
        <CompareTable rows={engineRows(a, b)} nameA={a.run.name} nameB={b.run.name} fair={fair.ok} caption="Engine measures for run A and run B" />
      </Panel>
      {fair.ok
        ? <Differences view={view} diffs={diffs} />
        : <Note>Conversations are matched one to one only for comparable runs.</Note>}
    </>
  );
}

function Differences({ view, diffs }: { view: LabView; diffs: CaseDiff[] }) {
  const nav = useLabNav(view.params);
  const kind = KINDS.find((k) => k === view.params.diff) ?? null;
  const rows = kind ? diffs.filter((d) => d.kind === kind) : diffs;
  const filters: [DiffKind | null, string, number][] = [
    [null, "All", diffs.length],
    ...KINDS.map((k): [DiffKind, string, number] => [k, KIND_LABEL[k], diffs.filter((d) => d.kind === k).length]),
  ];
  return (
    <Panel title="Conversation differences" note="Open a row to read both sides.">
      <div className="flex flex-wrap gap-2" role="group" aria-label="Filter by outcome">
        {filters.map(([k, label, n]) => (
          <button
            key={label} type="button" aria-pressed={kind === k} onClick={() => nav.set({ diff: k, pair: null })}
            className={`${buttonClass} ${kind === k ? "!border-primary !bg-primary-light !text-primary-dark" : ""}`}
          >
            {label} <span className="tabular-nums">({n})</span>
          </button>
        ))}
      </div>
      {rows.length === 0 && <p className="mt-3 text-sm text-ink-muted">No conversation is in this group.</p>}
      <ul className="mt-3 divide-y divide-border">
        {rows.map((d) => {
          const open = view.params.pair === d.key;
          const title = (d.a ?? d.b)!.title;
          return (
            <li key={d.key}>
              <button
                type="button" aria-expanded={open} onClick={() => nav.set({ pair: open ? null : d.key })}
                className="flex w-full items-center justify-between gap-3 py-2 text-left text-sm hover:bg-surface-mid focus-visible:ring-2 focus-visible:ring-primary"
              >
                <span className="min-w-0 break-words font-medium text-ink">{title}</span>
                <span className="flex shrink-0 items-center gap-2 text-xs text-ink-secondary">
                  {KIND_LABEL[d.kind]}
                  <ChevronDown size={14} aria-hidden className={open ? "rotate-180" : ""} />
                </span>
              </button>
              {open && (
                <div className="grid gap-4 pb-4 md:grid-cols-2">
                  <CaseSide side="A" c={d.a} tenant={view.data.tenant.id} />
                  <CaseSide side="B" c={d.b} tenant={view.data.tenant.id} />
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </Panel>
  );
}

function failureStep(c: EvalCase): string | null {
  const x = c.attribution;
  if (!x) return null;
  if (x.stage) return STAGE_LABEL[x.stage];
  return x.between ? `Between ${STAGE_LABEL[x.between[0]]} and ${STAGE_LABEL[x.between[1]]}` : "The evidence does not name a step";
}

function CaseSide({ side, c, tenant }: { side: "A" | "B"; c: EvalCase | null; tenant: string }) {
  if (!c) return <Note>Run {side} does not have this conversation.</Note>;
  return (
    <div className="min-w-0 space-y-2 rounded-lg border border-border p-3 text-sm">
      <p className="flex flex-wrap items-center gap-2 font-semibold text-ink">
        {side}: {ENGINE_LABEL[c.engine]} <GradeBadge grade={c.grade} />
      </p>
      <div>
        <p className="text-xs font-semibold text-ink-secondary">Memories</p>
        {c.memories === null ? <p className="text-ink-muted">Not recorded</p>
          : c.memories.length === 0 ? <p className="text-ink-muted">None kept</p>
          : (
            <ul className="list-disc space-y-1 pl-5">
              {c.memories.map((m) => (
                <li key={m.id} className="break-words">
                  {m.text} <span className="text-xs text-ink-muted">({m.status}
                    {m.engine === "mem0_oss" && m.certainty === null ? "; certainty: Mem0 does not record this" : ""})</span>
                </li>
              ))}
            </ul>
          )}
      </div>
      <div>
        <p className="text-xs font-semibold text-ink-secondary">Final reply</p>
        {c.finalReply === null ? <p className="text-ink-muted">Not recorded</p> : <RawText>{c.finalReply}</RawText>}
      </div>
      {c.problems.length > 0 && (
        <ul className="list-disc pl-5">
          {c.problems.map((p, i) => <li key={i} className="break-words">{problemLabel(p.kind)}: {p.text}</li>)}
        </ul>
      )}
      <div>
        <p className="text-xs font-semibold text-ink-secondary">Failure step</p>
        {c.grade === "passed" ? <p>None, it passed</p> : (
          <>
            <p className="flex flex-wrap items-center gap-2">
              <Value v={failureStep(c)} />
              {c.attribution && <ConfidenceBadge confidence={c.attribution.confidence} />}
            </p>
            {c.attribution && <p className="text-ink-secondary">{c.attribution.explanation}</p>}
          </>
        )}
      </div>
      <Link className="inline-block font-medium text-primary underline" href={labHref("replay", { tenant, run: c.runId, case: c.id })}>
        Replay conversation {side}
      </Link>
    </div>
  );
}
