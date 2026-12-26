"use client";
// Memory writers and reply models are judged apart: a comparison is fair only when that one model is the only change.
import Link from "next/link";
import { Trophy } from "lucide-react";
import { diffRuns } from "@/lib/memory-lab/compare";
import type { EvalRun, RegistryModel } from "@/lib/memory-lab/contract";
import { PROVENANCE_LABEL } from "@/lib/memory-lab/labels";
import { modelLabel } from "@/lib/memory-lab/registry";
import {
  modelComparable, modelOf, modelVerdict, noModelReason, replyRows, writerRows, type Side,
} from "@/lib/memory-lab/scorecard";
import { LabShell, useLabNav, type LabView } from "../_ui/shell";
import { CompareTable } from "../_ui/compare-table";
import { Badge, buttonClass, Note, Panel, ProvenanceBadge, SelectField, Value } from "../_ui/ui";
import { labHref } from "../sections";

type Role = "writer" | "reply";
const TABS: { role: Role; tab: string; label: string }[] = [
  { role: "writer", tab: "writers", label: "Memory writers" },
  { role: "reply", tab: "reply", label: "Reply models" },
];

export function ModelsClient({ view }: { view: LabView }) {
  const nav = useLabNav(view.params);
  const role: Role = view.params.tab === "reply" ? "reply" : "writer";
  const registry = view.data.registry;
  return (
    <LabShell view={view} slug="models" intro="Which memory writer and which reply model did better, judged apart. Each comparison may change only that one model.">
      <div className="space-y-4">
        <div role="group" aria-label="What to compare" className="flex flex-wrap gap-2">
          {TABS.map((t) => (
            <button
              key={t.tab} type="button" aria-pressed={role === t.role} onClick={() => nav.set({ tab: t.tab, other: null })}
              className={`${buttonClass} ${role === t.role ? "!border-primary !bg-primary-light !text-primary-dark" : ""}`}
            >
              {t.label}
            </button>
          ))}
        </div>
        <Panel title={role === "writer" ? "Memory writers on record" : "Reply models on record"} note={`From the ${registry.pricingVersion}. Being listed is not a test result.`}>
          <Registry models={role === "writer" ? registry.writers : registry.replyModels} />
        </Panel>
        {view.run && <Compare view={view} run={view.run} role={role} />}
      </div>
    </LabShell>
  );
}

const price = (v: number | null) => (v === null ? "Not recorded" : `$${v}`);

function Registry({ models }: { models: RegistryModel[] }) {
  if (!models.length) return <Note>No models are on record.</Note>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[46rem] text-left text-sm">
        <thead>
          <tr className="border-b border-border text-xs text-ink-secondary">
            {["Model", "Provider", "Price in / out, per 1M tokens", "Structured output", "Evaluation", "Production ready"].map((h) => (
              <th key={h} scope="col" className="py-2 pr-3 font-semibold">{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {models.map((m) => (
            <tr key={`${m.role}:${m.id}`} className="border-b border-border align-top last:border-0">
              <th scope="row" className="py-2 pr-3 font-medium text-ink">
                {m.label}
                <span className="block break-all text-xs font-normal text-ink-muted">{m.id}{m.serviceTier ? ` · ${m.serviceTier} tier` : ""}</span>
              </th>
              <td className="py-2 pr-3"><Value v={m.provider} /></td>
              <td className="py-2 pr-3">
                <span className="tabular-nums">{price(m.pricing.inputUsdPer1m)} / {price(m.pricing.outputUsdPer1m)}</span>
                <span className="block max-w-[18rem] text-xs text-ink-muted">Source: {m.pricing.source}</span>
                {!m.pricing.verified && <span className="block text-xs font-medium text-amber-800">Price not checked</span>}
              </td>
              <td className="py-2 pr-3">{m.structuredOutput === "unverified" ? "Not checked" : m.structuredOutput}</td>
              <td className="py-2 pr-3">{m.evaluationStatus === "not_evaluated" ? "Not evaluated" : m.evaluationStatus}</td>
              <td className="py-2 pr-3">{m.productionReady ? "Yes" : "No"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const sideOf = (view: LabView, run: EvalRun): Side => ({
  run, cases: view.data.cases.filter((c) => c.runId === run.id),
  ops: view.data.operations.filter((o) => o.runId === run.id), metrics: view.metrics[run.id] ?? [],
});

function demoModelPair(runs: EvalRun[], role: Role) {
  for (const a of runs.filter((r) => r.provenance === "synthetic_demo")) {
    const b = runs.find((r) => modelComparable(a, r, role).ok);
    if (b) return { a, b };
  }
  return null;
}

function Compare({ view, run, role }: { view: LabView; run: EvalRun; role: Role }) {
  const nav = useLabNav(view.params);
  const runs = view.data.runs;
  const blocked = noModelReason(run, role);
  const other = view.other && view.other.id !== run.id ? view.other : null;
  const word = role === "writer" ? "memory writer" : "reply model";
  const demo = demoModelPair(runs, role);
  const demoLink = demo ? (
    <p className="mt-2">
      <Link className="font-medium text-primary underline" href={labHref("models", { tenant: view.data.tenant.id, run: demo.a.id, other: demo.b.id, tab: role === "reply" ? "reply" : null })}>
        Open {demo.a.name} against {demo.b.name}
      </Link>{" "}
      (made-up data that shows how this screen works).
    </p>
  ) : <p className="mt-2">{view.data.tenant.name} has no demo runs. Pick a client at the top to see them.</p>;

  if (blocked) {
    return (
      <Note tone="warn" title={blocked}>
        <p>{run.name} cannot enter a {word} comparison. Pick another test run at the top.</p>
        {demoLink}
      </Note>
    );
  }
  const rest = runs.filter((r) => r.id !== run.id && !noModelReason(r, role));
  const fits = rest.filter((r) => modelComparable(run, r, role).ok);
  const option = (r: EvalRun, note: string) => ({ value: r.id, label: `${r.name} · ${modelLabel(modelOf(r, role))} · ${PROVENANCE_LABEL[r.provenance]}${note}` });
  return (
    <>
      <Panel title={`Compare two ${word}s`} note={`A is the test run picked at the top: ${run.name}, ${word} ${modelLabel(modelOf(run, role))}.`}>
        {rest.length === 0 ? <Note>No other run records a {word}.</Note> : (
          <SelectField
            label="Compare with (B)" value={other?.id ?? ""} className="max-w-xl" onChange={(id) => nav.set({ other: id || null })}
            options={[{ value: "", label: "Choose a run" }, ...fits.map((r) => option(r, "")),
              ...rest.filter((r) => !fits.includes(r)).map((r) => option(r, " · not comparable"))]}
          />
        )}
        {!other && (fits.length === 0 ? (
          <div className="mt-3">
            <Note tone="warn" title="No recommendation">
              <p>No other run changes only the {word}.</p>
              {demoLink}
            </Note>
          </div>
        ) : (
          <button type="button" className={`${buttonClass} mt-3`} onClick={() => nav.set({ other: fits[0].id })}>Compare with {fits[0].name}</button>
        ))}
      </Panel>
      {other && <Result view={view} a={sideOf(view, run)} b={sideOf(view, other)} role={role} />}
    </>
  );
}

function Result({ view, a, b, role }: { view: LabView; a: Side; b: Side; role: Role }) {
  const fair = modelComparable(a.run, b.run, role).ok;
  const said = modelVerdict(a.run, b.run, diffRuns(a.cases, b.cases), role);
  const best = [a, b].find((s) => s.run.id === said.winner);
  const rows = role === "writer" ? writerRows(a, b) : replyRows(a, b);
  const name = (s: Side) => `${modelLabel(modelOf(s.run, role))} (${s.run.name})`;
  return (
    <>
      <Note tone={fair ? "info" : "warn"} title={fair ? "Result" : "Not comparable, shown for reading only"}>
        {best && (
          <p className="mb-1">
            <Badge tone="bg-primary-light text-primary-dark ring-primary-200" Icon={Trophy}>Best measured: {modelLabel(modelOf(best.run, role))}</Badge>
          </p>
        )}
        <p>{said.text}</p>
        {best && best.run.provenance === "synthetic_demo" && <p className="mt-1 font-medium">This is made-up demo data, not a measurement of any model.</p>}
        {best && <p className="mt-1">Judged on whole conversations. It says nothing about other questions{view.data.tenant.isClient ? " or other clients" : ""}.</p>}
      </Note>
      <Panel title="Measure by measure">
        <p className="mb-2 flex flex-wrap items-center gap-2 text-sm text-ink-secondary">
          A <ProvenanceBadge provenance={a.run.provenance} /> B <ProvenanceBadge provenance={b.run.provenance} />
        </p>
        <CompareTable rows={rows} nameA={name(a)} nameB={name(b)} fair={fair} caption={`${role === "writer" ? "Writer" : "Reply model"} measures for A and B`} />
      </Panel>
    </>
  );
}
