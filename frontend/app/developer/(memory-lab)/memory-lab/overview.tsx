"use client";
import { ist } from "@/lib/memory-lab/time";
import Link from "next/link";
import { useRouter } from "next/navigation";
import type { EvalRun, Metric } from "@/lib/memory-lab/contract";
import { configLabel, ENGINE_LABEL, STAGE_LABEL } from "@/lib/memory-lab/labels";
import { formatMetric, metricValue } from "@/lib/memory-lab/metrics";
import { modelLabel } from "@/lib/memory-lab/registry";
import { LabShell, labHref, type LabView } from "./_ui/shell";
import { Facts, GradeBadge, MetricTile, Note, Panel, SeverityBadge } from "./_ui/ui";

const MAIN = ["extraction_accuracy", "fully_correct", "retrieval_accuracy", "reply_correctness"];
const GROUPS: { title: string; ids: string[] }[] = [
  { title: "Size of the test", ids: ["conversations", "messages"] },
  { title: "Memories", ids: ["extracted", "accepted", "rejected", "retrieved"] },
  { title: "Safety", ids: ["safety_violations", "unsupported", "stale"] },
  { title: "Money and time", ids: ["estimated_cost", "actual_cost", "latency_p50"] },
];
const TREND = ["extraction_accuracy", "fully_correct"];

/** Earlier and later runs of the same questions, same scorer, same setup. Anything else is not a trend. */
function history(run: EvalRun, runs: EvalRun[]): EvalRun[] {
  if (!run.datasetFingerprint || run.sequence === null) return [];
  const setup = (r: EvalRun) => JSON.stringify([r.engine, r.writerModel, r.replyModel, r.scoring, r.provenance, Object.entries(r.configuration).sort()]);
  return runs
    .filter((r) => r.datasetFingerprint === run.datasetFingerprint && r.sequence !== null && setup(r) === setup(run))
    .sort((a, b) => a.sequence! - b.sequence!);
}

export function OverviewClient({ view }: { view: LabView }) {
  const router = useRouter();
  const { data, run, metrics } = view;
  const mine = run ? metrics[run.id] ?? [] : [];
  const pick = (ids: string[], from = mine) => ids.map((id) => from.find((m) => m.id === id)).filter((m): m is Metric => m !== undefined);
  const open = (m: Metric) => router.push(labHref("evaluations", { tenant: data.tenant.id, run: run!.id, metric: m.id }));
  const failed = data.cases.filter((c) => c.runId === run?.id && (c.grade === "failed" || c.grade === "partial"));
  const incidents = data.incidents.filter((i) => i.open && i.runId === run?.id);
  const trend = run ? history(run, data.runs) : [];

  return (
    <LabShell view={view} slug="" intro="How well one test run remembered, and what went wrong. Each run stands alone: simulated, real and demo results are never added together.">
      {run && (
        <div className="space-y-6">
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">{pick(MAIN).map((m) => <MetricTile key={m.id} metric={m} onOpen={open} />)}</div>

          <div className="grid gap-4 lg:grid-cols-[2fr_1fr]">
            <Panel title="What went wrong" note={`${failed.length} conversations need a look`}>
              {failed.length === 0 ? <Note>No graded conversation failed in this run.</Note> : (
                <ul className="max-h-96 divide-y divide-border-subtle overflow-y-auto">
                  {failed.map((c) => (
                    <li key={c.id}>
                      <Link href={labHref(c.messages ? "replay" : "evaluations", { tenant: data.tenant.id, run: run.id, case: c.id })}
                        className="flex flex-wrap items-center justify-between gap-2 rounded px-1 py-2 text-sm hover:bg-surface-mid">
                        <span className="min-w-0 flex-1 break-words font-medium text-ink">{c.title}</span>
                        <span className="text-ink-secondary">
                          {c.attribution?.stage ? STAGE_LABEL[c.attribution.stage] : c.attribution?.between ? "After the writer" : "Cause not recorded"}
                        </span>
                        <GradeBadge grade={c.grade} />
                      </Link>
                    </li>
                  ))}
                </ul>
              )}
            </Panel>
            <Panel title="This run">
              <Facts rows={[
                ["Client", data.tenant.name],
                ["Agent", data.tenant.agents.map((a) => a.name).join(", ") || null],
                ["Engine", ENGINE_LABEL[run.engine]],
                ["Writer model", modelLabel(run.writerModel)],
                ["Reply model", modelLabel(run.replyModel)],
                ["Questions", run.dataset],
                ["Date", ist(run.startedAt)],
                ["Status", { completed: "Finished", blocked: "Blocked", partial: "Did not finish" }[run.status]],
                ["Scored by", run.scoring],
                ...Object.entries(run.configuration).map(([k, v]): [string, string] => [configLabel(k), v]),
              ]} />
              {run.description && <p className="mt-3 text-sm text-ink-secondary">{run.description}</p>}
            </Panel>
          </div>

          {GROUPS.map((g) => (
            <section key={g.title}>
              <h2 className="mb-2 text-base font-semibold text-ink">{g.title}</h2>
              <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">{pick(g.ids).map((m) => <MetricTile key={m.id} metric={m} onOpen={open} />)}</div>
            </section>
          ))}

          <Panel title="Over time" note="Only runs with the same questions, scorer and setup.">
            {trend.length < 2 ? <Note>No earlier run can be compared fairly with this one, so there is no trend to show.</Note> : (
              <div className="overflow-x-auto"><table className="w-full min-w-[480px] text-sm" data-testid="trend">
                <thead><tr className="text-left text-ink-muted"><th className="py-1 font-medium">Run</th>
                  {pick(TREND).map((m) => <th key={m.id} className="font-medium">{m.label}</th>)}</tr></thead>
                <tbody>{trend.map((r) => (
                  <tr key={r.id} className={`border-t border-border-subtle ${r.id === run.id ? "font-semibold" : ""}`}>
                    <td className="py-2 pr-3">{r.name}{r.id === run.id ? " (this run)" : ""}</td>
                    {pick(TREND, metrics[r.id] ?? []).map((m) => {
                      const v = metricValue(m);
                      return (
                        <td key={m.id} className="pr-3"><span className="tabular-nums">{formatMetric(m)}</span>
                          {v !== null && <span className="ml-2 inline-block h-2 w-24 rounded bg-surface-mid align-middle" aria-hidden><span className="block h-2 rounded bg-primary" style={{ width: `${v * 100}%` }} /></span>}
                        </td>
                      );
                    })}
                  </tr>
                ))}</tbody>
              </table></div>
            )}
          </Panel>

          <Panel title="Open incidents in this run" note="From recorded files. This report excludes live traffic."
            action={<Link className="text-sm font-medium text-primary hover:underline" href={labHref("health", { tenant: data.tenant.id })}>All alerts</Link>}>
            {incidents.length === 0 ? <Note>No incident record exists for this run. That does not mean nothing went wrong.</Note> : (
              <ul className="space-y-2">{incidents.slice(0, 6).map((i) => (
                <li key={i.id} className="flex flex-wrap items-center gap-2 text-sm"><SeverityBadge severity={i.severity} /><span className="text-ink">{i.title}</span></li>
              ))}</ul>
            )}
          </Panel>
        </div>
      )}
    </LabShell>
  );
}
