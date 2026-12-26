"use client";
// Spending and speed of one run. Read only: no control here can settle, release or approve money.
import Link from "next/link";
import { AlertTriangle, CheckCircle2, CircleHelp, Clock, MinusCircle, type LucideIcon } from "lucide-react";
import type { ReservationState } from "@/lib/memory-lab/contract";
import { toInr } from "@/lib/memory-lab/cost";
import type { ExchangeRate, SpendOperation } from "@/lib/memory-lab/contract";
import {
  KINDS, STATES, STATE_HELP, STATE_LABEL, budgetUse, costView, fmtInr, fmtTime, fmtUsd, unitCost,
} from "@/lib/memory-lab/cost-view";
import { ENGINE_LABEL } from "@/lib/memory-lab/labels";
import { modelLabel } from "@/lib/memory-lab/registry";
import { useLabNav, LabShell, type LabView } from "../_ui/shell";
import { Badge, Facts, MetricTile, Note, Panel, ProvenanceBadge, SelectField, Value, buttonClass } from "../_ui/ui";
import { labHref } from "../sections";
import { Simulator } from "./simulator";

const th = "px-2 py-1.5 text-left text-xs font-semibold text-ink-secondary";
const td = "px-2 py-1.5 align-top";
const link = "font-medium text-primary underline underline-offset-2";
const count = (n: number) => n.toLocaleString("en-IN");

const STATE_STYLE: Record<ReservationState, { tone: string; Icon: LucideIcon }> = {
  settled: { tone: "bg-emerald-50 text-emerald-800 ring-emerald-200", Icon: CheckCircle2 },
  reserved: { tone: "bg-sky-50 text-sky-800 ring-sky-200", Icon: Clock },
  unresolved: { tone: "bg-rose-50 text-rose-800 ring-rose-200", Icon: CircleHelp },
  overrun: { tone: "bg-amber-50 text-amber-800 ring-amber-200", Icon: AlertTriangle },
  released_unbilled: { tone: "bg-slate-50 text-slate-600 ring-slate-200", Icon: MinusCircle },
};
function StateBadge({ state }: { state: ReservationState }) {
  const s = STATE_STYLE[state];
  return <Badge tone={s.tone} Icon={s.Icon} title={STATE_HELP[state]}>{STATE_LABEL[state]}</Badge>;
}

function Money({ usd, rate }: { usd: number | null; rate: ExchangeRate }) {
  if (usd === null) return <span className="text-ink-muted">Not recorded</span>;
  return <span className="tabular-nums">{fmtUsd(usd)} <span className="text-ink-muted">({fmtInr(toInr(usd, rate))})</span></span>;
}

export function CostClient({ view }: { view: LabView }) {
  const { run, data } = view;
  return (
    <LabShell view={view} slug="cost" showRun={Boolean(run)} intro="What the selected test run spent, how fast it answered, and what is left in the budgets. Read only.">
      <div className="space-y-4">
        {run ? <RunCost view={view} /> : <Note>No test runs for {data.tenant.name} yet. The simulator below still works.</Note>}
        <Budgets view={view} />
        <Simulator key={data.tenant.id} registry={data.registry} />
      </div>
    </LabShell>
  );
}

function RunCost({ view }: { view: LabView }) {
  const { data, params } = view;
  const run = view.run!;
  const rate = data.registry.exchangeRate;
  const v = costView(data.operations.filter((o) => o.runId === run.id));
  const t = v.totals;
  const metric = (id: string) => view.metrics[run.id]?.find((m) => m.id === id);

  if (v.ops.length === 0) {
    const cost = metric("actual_cost");
    const cases = data.cases.filter((c) => c.runId === run.id);
    const recorded = cases.filter((c) => c.usage.costInr !== null).length;
    return (
      <Panel title="Cost of this run">
        <Note>
          There is no call-by-call spending record for this run, so there is no breakdown by call, state, model or wait.
          At most a cost written in its result file is available.
        </Note>
        {cost && <div className="mt-3 max-w-sm"><MetricTile metric={cost} /></div>}
        <p className="mt-2 text-sm text-ink-secondary">
          {recorded} of {cases.length} conversations in this run recorded a cost.
        </p>
      </Panel>
    );
  }

  const stopped = v.ops.filter((o) => o.state === "unresolved");
  const halted = run.status === "blocked" || data.budgets.some((b) => b.key === run.id && b.halted);
  const opHref = (id: string) => `${labHref("cost", { tenant: data.tenant.id, run: run.id, op: id })}#calls`;
  const noneEstimated = v.noEstimate > 0 && t.estimatedUsd === 0;
  const amounts: [string, number | null, string][] = [
    ["Confirmed", t.confirmedUsd, "Billed for certain."],
    ["Reserved", t.reservedUsd, "Set aside for calls not finished."],
    ["Unresolved", t.unresolvedUsd, "May or may not have been billed."],
    ["Counted against the budget", t.committedUsd, "Confirmed + reserved + unresolved."],
    ["Estimated", noneEstimated ? null : t.estimatedUsd, "What the calls were expected to cost. Never added to confirmed."],
  ];

  const conversations = metric("conversations")?.numerator ?? null;
  const stored = metric("accepted")?.numerator ?? null;
  const correct = metric("reply_correctness")?.numerator ?? null;
  // With nothing billed yet, the cost per unit is unknown, not $0.
  const billed = t.counts.settled + t.counts.overrun > 0 ? t.confirmedUsd : null;
  const units = [
    unitCost("Per conversation", billed, conversations),
    unitCost("Per stored memory", billed, stored),
    unitCost("Per correct reply", billed, correct),
  ];
  const incomplete = t.counts.reserved + t.counts.unresolved + t.unpriced.length;

  return (
    <>
      {stopped.length > 0 && halted && (
        <Note tone="bad" title="The bill nobody can confirm">
          {stopped.map((o) => (
            <p key={o.id}><Link href={opHref(o.id)} className={link}>Open the unresolved call {o.operationId}</Link></p>
          ))}
        </Note>
      )}

      <Panel title="Money" note={`₹${rate.usdToInr} per $1, fixed number in the code, not checked. Prices: ${data.registry.pricingVersion}.`}>
        <dl className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
          {amounts.map(([label, usd, help]) => (
            <div key={label} className="rounded-lg bg-surface-mid p-3">
              <dt className="text-sm font-medium text-ink-secondary">{label}</dt>
              <dd className="mt-1 text-lg font-semibold text-ink"><Money usd={usd} rate={rate} /></dd>
              <p className="mt-1 text-xs text-ink-muted">{help}</p>
            </div>
          ))}
        </dl>
        {t.unpriced.length > 0 && (
          <div className="mt-3">
            <Note tone="warn" title={`${t.unpriced.length} calls have no price, so the amounts above are at least this much`}>
              {t.unpriced.map((id) => <p key={id}><Link href={opHref(id)} className={link}>{id}</Link></p>)}
            </Note>
          </div>
        )}
        {v.noEstimate > 0 && <p className="mt-2 text-sm text-ink-secondary">{v.noEstimate} calls have no estimate, so they are left out of Estimated.</p>}
      </Panel>

      <div className="grid gap-4 lg:grid-cols-2">
        <Panel title="Calls and tokens">
          <Facts rows={[
            ["Writer calls", count(t.calls.writer)],
            ["Reply calls", count(t.calls.reply)],
            ["Embedding calls", count(t.calls.embedding)],
            ["Retries", `${count(t.calls.retry)} (each is also counted in one of the three above)`],
            ["Tokens in", v.noTokens === v.ops.length ? null : count(t.tokens.input)],
            ["Tokens out", v.noTokens === v.ops.length ? null : count(t.tokens.output)],
            ["Tokens cached", v.ops.every((o) => o.tokens.cached === null) ? null : count(t.tokens.cached)],
          ]} />
          {v.noTokens > 0 && <p className="mt-2 text-sm text-ink-secondary">{v.noTokens} calls did not record tokens.</p>}
        </Panel>

        <Panel title="Cost per unit" note="Confirmed money only, for this run.">
          <Facts rows={units.map((u): [string, React.ReactNode] => [
            u.label,
            u.usd === null
              ? <span className="text-ink-muted">Not evaluated: {u.reason}</span>
              : <><Money usd={u.usd} rate={rate} /> <span className="text-ink-muted">÷ {count(u.divisor!)}</span></>,
          ])} />
          {incomplete > 0 && (
            <p className="mt-2 text-sm text-ink-secondary">{incomplete} calls are not confirmed or not priced, so these are lower limits.</p>
          )}
        </Panel>
      </div>

      <Panel title="Wait per call">
        <div className="overflow-x-auto">
          <table className="w-full min-w-[26rem] text-sm">
            <thead><tr>{["Kind", "Calls", "With a time", "Typical (p50)", "Slow (p95)"].map((h) => <th key={h} scope="col" className={th}>{h}</th>)}</tr></thead>
            <tbody>
              {v.latency.map((l) => (
                <tr key={l.kind} className="border-t border-border">
                  <th scope="row" className={`${td} text-left font-medium capitalize`}>{l.kind}</th>
                  <td className={td}>{l.calls}</td>
                  <td className={td}>{l.recorded}</td>
                  <td className={td}><Value v={l.p50 === null ? null : `${count(l.p50)} ms`} /></td>
                  <td className={td}><Value v={l.p95 === null ? null : `${count(l.p95)} ms`} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>

      <div id="calls" className="scroll-mt-4"><Operations view={view} ops={v.ops} params={params} /></div>
    </>
  );
}

function Operations({ view, ops, params }: { view: LabView; ops: SpendOperation[]; params: Record<string, string> }) {
  const nav = useLabNav(params);
  const rate = view.data.registry.exchangeRate;
  const kind = KINDS.find((k) => k === params.kind);
  const state = STATES.find((s) => s === params.state);
  const rows = ops.filter((o) => (!kind || o.kind === kind) && (!state || o.state === state));
  const open = ops.find((o) => o.id === params.op);
  const known = new Set(view.data.cases.map((c) => c.id));

  const conversation = (o: SpendOperation) => {
    if (!o.caseId) return <span className="text-ink-muted">Not recorded</span>;
    if (!known.has(o.caseId)) return <span className="text-ink-muted">{o.caseId} (not among the recorded conversations of this run)</span>;
    return <Link className={link} href={labHref("replay", { tenant: view.data.tenant.id, run: o.runId, case: o.caseId })}>{o.caseId}</Link>;
  };

  return (
    <Panel title="Calls" note="Read only. Nothing here can settle, release or approve a payment.">
      <div className="mb-3 flex flex-wrap gap-3">
        <SelectField label="Kind" value={kind ?? ""} onChange={(k) => nav.set({ kind: k || null, op: null })}
          options={[{ value: "", label: "All kinds" }, ...KINDS.map((k) => ({ value: k, label: k }))]} />
        <SelectField label="State" value={state ?? ""} onChange={(s) => nav.set({ state: s || null, op: null })}
          options={[{ value: "", label: "All states" }, ...STATES.map((s) => ({ value: s, label: STATE_LABEL[s] }))]} />
      </div>

      {params.op && !open && <Note tone="warn">The call named in the address is not part of this run.</Note>}
      {open && (
        <div className="mb-3 rounded-lg border border-border p-3">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <h3 className="min-w-0 break-all text-sm font-semibold text-ink">{open.id}</h3>
            <button type="button" className={buttonClass} onClick={() => nav.set({ op: null })}>Close</button>
          </div>
          <p className="mb-2 flex flex-wrap items-center gap-2 text-sm text-ink-secondary"><StateBadge state={open.state} />{STATE_HELP[open.state]}</p>
          <Facts rows={[
            ["Operation", open.operationId],
            ["Kind", open.kind],
            ["Retry", open.isRetry ? "Yes" : "No"],
            ["Engine", ENGINE_LABEL[open.engine]],
            ["Model", modelLabel(open.modelId)],
            ["Model id", open.modelId],
            ["Provider", open.provider],
            ["Estimated", <Money key="e" usd={open.estimatedUsd} rate={rate} />],
            ["Confirmed", <Money key="a" usd={open.actualUsd} rate={rate} />],
            ["Tokens in", open.tokens.input],
            ["Tokens out", open.tokens.output],
            ["Tokens cached", open.tokens.cached],
            ["Wait", open.latencyMs === null ? null : `${count(open.latencyMs)} ms`],
            ["Error code", open.errorCode],
            ["HTTP status", open.httpStatus],
            ["Created", fmtTime(open.createdAt)],
            ["Updated", fmtTime(open.updatedAt)],
            ["Run", open.runId],
            ["Conversation", conversation(open)],
            ["Kind of record", <ProvenanceBadge key="p" provenance={open.provenance} />],
          ]} />
        </div>
      )}

      <div className="max-h-[32rem] overflow-auto">
        <table className="w-full min-w-[44rem] text-sm">
          <thead><tr>{["Call", "Kind", "State", "Estimated", "Confirmed", "Conversation"].map((h) => <th key={h} scope="col" className={th}>{h}</th>)}</tr></thead>
          <tbody>
            {rows.map((o) => (
              <tr key={o.id} className={`border-t border-border ${o.id === open?.id ? "bg-primary-light" : ""}`}>
                <td className={`${td} max-w-[18rem] break-all`}>
                  <button type="button" aria-expanded={o.id === open?.id} className={`${link} text-left`} onClick={() => nav.set({ op: o.id === open?.id ? null : o.id })}>
                    {o.operationId}
                  </button>
                </td>
                <td className={td}>{o.kind}{o.isRetry ? " (retry)" : ""}</td>
                <td className={td}><StateBadge state={o.state} /></td>
                <td className={td}><Money usd={o.estimatedUsd} rate={rate} /></td>
                <td className={td}><Money usd={o.actualUsd} rate={rate} /></td>
                <td className={`${td} break-all`}>{conversation(o)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {rows.length === 0 && <p className="p-3 text-sm text-ink-muted">No calls match these filters.</p>}
      </div>
    </Panel>
  );
}

function Budgets({ view }: { view: LabView }) {
  const { data } = view;
  const rate = data.registry.exchangeRate;
  const uses = budgetUse(data.budgets, data.operations, data.runs.map((r) => r.id));
  const nameOf = (id: string) => data.runs.find((r) => r.id === id)?.name ?? id;
  return (
    <Panel title="Budgets" note="Each call counts against one budget: its run's own budget if it has one, otherwise the client's. Used means confirmed + reserved + unresolved.">
      {uses.length === 0 ? <p className="text-sm text-ink-muted">No budget is recorded for {data.tenant.name}.</p> : (
        <div className="grid gap-3 md:grid-cols-2">
          {uses.map((u) => (
            <div key={u.budget.key} className="rounded-lg border border-border p-3">
              <div className="mb-2 flex flex-wrap items-center gap-2">
                <h3 className="text-sm font-semibold text-ink">{u.runId ? `Run: ${nameOf(u.runId)}` : `Client: ${data.tenant.name}`}</h3>
                <ProvenanceBadge provenance={u.budget.provenance} />
              </div>
              <Facts rows={[
                ["Cap", <Money key="c" usd={u.budget.capUsd} rate={rate} />],
                ["Used", <Money key="u" usd={u.usedUsd} rate={rate} />],
                ["Remaining", <Money key="r" usd={u.remainingUsd} rate={rate} />],
                ["Counted", `${count(u.calls)} calls in ${count(u.runs)} ${u.runs === 1 ? "run" : "runs"}`],
                ["Stop on unresolved", u.budget.haltOnUnresolved ? "Yes" : "No"],
                ["Halted", u.budget.halted ? `Yes: ${u.budget.haltReason ?? "no reason recorded"}` : "No"],
              ]} />
              {u.unpriced > 0 && <p className="mt-2 text-sm text-amber-900">{u.unpriced} calls have no price: Used is at least this, Remaining at most.</p>}
            </div>
          ))}
        </div>
      )}
    </Panel>
  );
}
