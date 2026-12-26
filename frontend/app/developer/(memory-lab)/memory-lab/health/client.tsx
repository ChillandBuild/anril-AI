"use client";
// Problems found in recorded data, and which checks have no data at all. No live feed, so nothing here is "healthy".
import Link from "next/link";
import { CheckCircle2, CircleDashed } from "lucide-react";
import type { Incident, Severity } from "@/lib/memory-lab/contract";
import { fmtTime } from "@/lib/memory-lab/cost-view";
import { SEVERITY_LABEL, problemLabel } from "@/lib/memory-lab/labels";
import { LabShell, useLabNav, type LabView } from "../_ui/shell";
import { Badge, Note, Panel, ProvenanceBadge, SelectField, SeverityBadge, Value } from "../_ui/ui";
import { labHref } from "../sections";

const SEVERITY_ORDER: Severity[] = ["critical", "high", "medium", "low"];

// `derived` = something turns recorded data into this kind of incident today. Without it, "0 found" would be a guess.
const CHECKS: { kind: string; label: string; derived: boolean }[] = [
  { kind: "writer_failure", label: "Writer failure", derived: true },
  { kind: "embedding_failure", label: "Embedding failure", derived: false },
  { kind: "retrieval_failure", label: "Retrieval failure", derived: true },
  { kind: "storage_failure", label: "Storage failure", derived: true },
  { kind: "queue_backlog", label: "Queue backlog", derived: false },
  { kind: "duplicate_operation", label: "Duplicate operations", derived: false },
  { kind: "model_mismatch", label: "Model mismatch", derived: false },
  { kind: "malformed_output", label: "Malformed structured output", derived: false },
  { kind: "unresolved_billing", label: "Unresolved billing", derived: true },
  { kind: "high_latency", label: "High latency", derived: false },
  { kind: "unsupported_memory", label: "Unsupported memories", derived: true },
  { kind: "privileged_instruction", label: "Privileged instruction attempts", derived: true },
  { kind: "tenant_isolation", label: "Tenant isolation failures", derived: false },
];
const kindLabel = (kind: string) => CHECKS.find((c) => c.kind === kind)?.label ?? problemLabel(kind);
const link = "font-medium text-primary underline underline-offset-2";

export function HealthClient({ view }: { view: LabView }) {
  return (
    <LabShell view={view} slug="health" showRun={false} intro="Problems found in recorded test data, and which checks nothing records yet.">
      <div className="space-y-4">
        <Panel title="Live">
          <Note>No live feed is connected to this report. This page does not watch anything and cannot say whether the system is healthy right now.</Note>
        </Panel>
        <Recorded view={view} />
        <Coverage view={view} />
      </div>
    </LabShell>
  );
}

function Recorded({ view }: { view: LabView }) {
  const { data, params } = view;
  const nav = useLabNav(params);
  const all = data.incidents.filter((i) => i.feed === "historical");
  const severity = SEVERITY_ORDER.find((s) => s === params.severity);
  const kinds = Array.from(new Set(all.map((i) => i.kind))).sort();
  const runIds = Array.from(new Set(all.map((i) => i.runId).filter((r): r is string => r !== null)));
  const kind = kinds.find((k) => k === params.kind);
  const runId = runIds.find((r) => r === params.frun);
  const status = params.status === "open" || params.status === "closed" ? params.status : "";
  const runName = (id: string) => data.runs.find((r) => r.id === id)?.name ?? id;

  const rows = all
    .filter((i) => (!severity || i.severity === severity) && (!kind || i.kind === kind) && (!runId || i.runId === runId) && (!status || i.open === (status === "open")))
    .sort((a, b) => SEVERITY_ORDER.indexOf(a.severity) - SEVERITY_ORDER.indexOf(b.severity) || (b.at ?? "").localeCompare(a.at ?? ""));

  const links = (i: Incident) => (
    <div className="flex flex-wrap gap-x-4 gap-y-1">
      {i.caseId && <Link className={link} href={labHref("traces", { tenant: data.tenant.id, run: i.runId, case: i.caseId })}>Open in Pipeline Traces</Link>}
      {i.operationId && <Link className={link} href={labHref("cost", { tenant: data.tenant.id, run: i.runId, op: i.operationId }) + "#calls"}>Open the call in Cost</Link>}
    </div>
  );

  return (
    <Panel title="Recorded earlier" note={`${rows.length} of ${all.length} shown, most severe first, then newest. Times are UTC.`}>
      <div className="mb-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <SelectField label="Severity" value={severity ?? ""} onChange={(v) => nav.set({ severity: v || null })}
          options={[{ value: "", label: "All severities" }, ...SEVERITY_ORDER.map((s) => ({ value: s, label: SEVERITY_LABEL[s] }))]} />
        <SelectField label="Kind" value={kind ?? ""} onChange={(v) => nav.set({ kind: v || null })}
          options={[{ value: "", label: "All kinds" }, ...kinds.map((k) => ({ value: k, label: kindLabel(k) }))]} />
        <SelectField label="Open or closed" value={status} onChange={(v) => nav.set({ status: v || null })}
          options={[{ value: "", label: "Open and closed" }, { value: "open", label: "Open" }, { value: "closed", label: "Closed" }]} />
        <SelectField label="Run" value={runId ?? ""} onChange={(v) => nav.set({ frun: v || null })}
          options={[{ value: "", label: "All runs" }, ...runIds.map((r) => ({ value: r, label: runName(r) }))]} />
      </div>
      {rows.length === 0 ? (
        <p className="text-sm text-ink-muted">
          {all.length === 0 ? `No incident is recorded for ${data.tenant.name}. That does not prove nothing went wrong.` : "No incidents match these filters."}
        </p>
      ) : (
        <ul className="divide-y divide-border">
          {rows.map((i) => (
            <li key={i.id} className="space-y-1 py-3 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <SeverityBadge severity={i.severity} />
                {i.open
                  ? <Badge tone="bg-amber-50 text-amber-800 ring-amber-200" Icon={CircleDashed}>Open</Badge>
                  : <Badge Icon={CheckCircle2}>Closed</Badge>}
                <ProvenanceBadge provenance={i.provenance} />
                <h3 className="font-semibold text-ink">{i.title}</h3>
              </div>
              <p className="break-words text-ink-secondary">{i.detail}</p>
              <p className="break-words text-ink-muted">
                {kindLabel(i.kind)} · <Value v={fmtTime(i.at)} missing="Time not recorded" /> · {i.runId ? runName(i.runId) : "Run not recorded"}
              </p>
              {links(i)}
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}

function Coverage({ view }: { view: LabView }) {
  const { data } = view;
  // Only the made-up demo runs record steps and calls in enough detail to raise an incident.
  const detailed = data.runs.some((r) => r.format === "demo@1");
  const extra = Array.from(new Set(data.incidents.map((i) => i.kind))).filter((k) => !CHECKS.some((c) => c.kind === k));
  const checks = [...CHECKS, ...extra.map((k) => ({ kind: k, label: kindLabel(k), derived: true }))];

  return (
    <Panel title="What can be checked" note="A count of 0 appears only where the data could have shown a problem. Imported result files raise no incidents.">
      <div className="overflow-x-auto">
        <table className="w-full min-w-[26rem] text-sm">
          <thead>
            <tr>{["Check", "Found in recorded data", "From"].map((h) => <th key={h} scope="col" className="px-2 py-1.5 text-left text-xs font-semibold text-ink-secondary">{h}</th>)}</tr>
          </thead>
          <tbody>
            {checks.map((c) => {
              const found = data.incidents.filter((i) => i.kind === c.kind);
              const known = found.length > 0 || (c.derived && detailed);
              const from = Array.from(new Set(found.map((i) => i.provenance)));
              return (
                <tr key={c.kind} className="border-t border-border">
                  <th scope="row" className="px-2 py-1.5 text-left font-medium">{c.label}</th>
                  <td className="px-2 py-1.5">
                    {known ? <span className="tabular-nums">{found.length} found</span> : <span className="text-ink-muted">Not recorded by any source yet</span>}
                  </td>
                  <td className="px-2 py-1.5">
                    {from.length ? from.map((p) => <ProvenanceBadge key={p} provenance={p} />) : known ? <ProvenanceBadge provenance="synthetic_demo" /> : <span className="text-ink-muted">Nothing</span>}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}
