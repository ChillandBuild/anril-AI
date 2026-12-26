"use client";
import { ArrowDown } from "lucide-react";
import { stagesFor } from "@/lib/memory-lab/attribution";
import type { EvalCase, StageEvent, StageId } from "@/lib/memory-lab/contract";
import { ENGINE_LABEL, STAGE_LABEL } from "@/lib/memory-lab/labels";
import { modelLabel } from "@/lib/memory-lab/registry";
import { traceFor } from "@/lib/memory-lab/replay";
import { CaseLinks, CasePicker, FailureSummary, selectedCase } from "../_ui/case";
import { LabShell, useLabNav, type LabView } from "../_ui/shell";
import { Badge, Facts, Highlighted, Note, Panel, RawText, SelectField, StatusBadge } from "../_ui/ui";

const WHOLE = "whole-case";
const blank = (stage: StageId): StageEvent => ({
  stage, status: "not_instrumented", summary: null, input: null, output: null, evidence: [], modelId: null, latencyMs: null, tokens: null,
  costInr: null, retries: null, error: null, decision: null, rejectionReason: null, billingOperationId: null, at: null,
});

/** The message to open: the one asked for, else the first with a failed step, else the case-level record. */
function openMessage(c: EvalCase, asked: string | undefined): string {
  if (asked === WHOLE || c.messages?.some((m) => m.id === asked)) return asked!;
  const failed = c.traces?.find((t) => t.stages.some((s) => s.status === "failed"));
  if (failed) return failed.messageId;
  if (c.caseStages.length > 0) return WHOLE;
  return c.traces?.[0]?.messageId ?? c.messages?.[0]?.id ?? WHOLE;
}

export function TracesClient({ view }: { view: LabView }) {
  const nav = useLabNav(view.params);
  const c = selectedCase(view);
  return (
    <LabShell view={view} slug="traces" intro="Every step between a message and the reply. The first step recorded as failed is the cause; later failures are its consequences.">
      {!c ? <Note>This run has no conversations for this client.</Note> : (
        <div className="space-y-4">
          <CasePicker view={view} current={c} onPick={(id) => nav.set({ case: id, message: null, stage: null })} />
          <Panel title="Diagnosis" action={<CaseLinks c={c} skip="traces" messageId={view.params.message} />}>
            <FailureSummary c={c} onStage={(stage) => nav.set({ stage, message: null })} />
          </Panel>
          <Pipeline c={c} view={view} />
        </div>
      )}
    </LabShell>
  );
}

function Pipeline({ c, view }: { c: EvalCase; view: LabView }) {
  const nav = useLabNav(view.params);
  const messageId = openMessage(c, view.params.message);
  const message = c.messages?.find((m) => m.id === messageId) ?? null;
  const trace = message ? traceFor(c, message.id) : null;
  const recorded = messageId === WHOLE ? c.caseStages : trace?.stages ?? [];
  const steps = stagesFor(c.engine).map((s) => recorded.find((e) => e.stage === s) ?? blank(s));
  const cause = c.attribution?.stage ?? null;
  const selected = steps.find((s) => s.stage === view.params.stage)
    ?? steps.find((s) => s.status === "failed") ?? steps.find((s) => s.status !== "not_instrumented") ?? steps[0];
  const options = [
    ...(c.caseStages.length > 0 || !c.messages ? [{ value: WHOLE, label: "Whole conversation (recorded once)" }] : []),
    ...(c.messages ?? []).map((m, i) => ({
      value: m.id, label: `${i + 1}. ${m.role === "user" ? "User" : "Assistant"}: ${Array.from(m.content).slice(0, 60).join("")}`,
    })),
  ];
  const nothing = steps.every((s) => s.status === "not_instrumented");

  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(18rem,26rem)_1fr]">
      <Panel title={`${ENGINE_LABEL[c.engine]} path`} note={c.engine === "mem0_oss" ? "Mem0's own steps, not Ninai's." : undefined}>
        <SelectField label="Message" value={messageId} options={options} onChange={(m) => nav.set({ message: m, stage: null })} className="mb-3" />
        {nothing && <div className="mb-3"><Note tone="warn">No step was recorded for this message, so what happened can&apos;t be reconstructed.</Note></div>}
        <ol data-testid="pipeline">
          {steps.map((s, i) => (
            <li key={s.stage}>
              {i > 0 && <ArrowDown size={14} className="mx-auto my-0.5 text-slate-300" aria-hidden />}
              <button type="button" data-stage={s.stage} data-status={s.status} aria-pressed={s.stage === selected.stage} onClick={() => nav.set({ message: messageId, stage: s.stage })}
                className={`flex w-full flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2 text-left text-sm hover:bg-surface-mid ${
                  s.stage === selected.stage ? "border-primary ring-2 ring-primary/30" : s.status === "failed" ? "border-rose-300" : "border-border-subtle"}`}>
                <span className="font-medium text-ink">{STAGE_LABEL[s.stage]}</span>
                <span className="flex flex-wrap gap-1">
                  {s.stage === cause && s.status === "failed" && <Badge tone="bg-rose-600 text-white ring-rose-600">Cause</Badge>}
                  {s.stage !== cause && c.attribution?.downstream.includes(s.stage) && (s.status === "failed" || s.status === "warning") && <Badge>Consequence</Badge>}
                  <StatusBadge status={s.status} />
                </span>
              </button>
            </li>
          ))}
        </ol>
      </Panel>
      <StageDetail s={selected} c={c} />
    </div>
  );
}

function StageDetail({ s, c }: { s: StageEvent; c: EvalCase }) {
  const num = (v: number | null, unit = "") => (v === null ? null : `${v.toLocaleString("en-IN")}${unit}`);
  const block = (title: string, text: string | null) => (
    <div><h3 className="mb-1 text-sm font-semibold text-ink">{title}</h3>{text === null ? <p className="text-sm text-ink-muted">Not recorded</p> : <RawText>{text}</RawText>}</div>
  );
  return (
    <Panel title={STAGE_LABEL[s.stage]} action={<StatusBadge status={s.status} />} className="lg:sticky lg:top-4 lg:self-start">
      <div className="space-y-4" data-testid="stage-detail">
        {s.status === "not_instrumented"
          ? <Note>The source did not record this step. That is not a pass and not a failure.</Note>
          : s.summary && <p className="text-sm text-ink">{s.summary}</p>}
        {s.error && <Note tone="bad" title="Error">{s.error}</Note>}
        {s.rejectionReason && <Note tone="warn" title="Reason">{s.rejectionReason}</Note>}
        {block("What went in", s.input)}
        {block("What came out", s.output)}
        <div><h3 className="mb-1 text-sm font-semibold text-ink">Evidence</h3>
          {s.evidence.length === 0 ? <p className="text-sm text-ink-muted">Not recorded</p> : (
            <ul className="space-y-2">{s.evidence.map((e, i) => {
              const m = c.messages?.find((x) => x.id === e.messageId);
              return <li key={i} className="rounded-lg border border-border-subtle p-2 text-sm text-ink">
                <span className="block text-xs text-ink-muted">Message {e.messageId}</span>
                {m ? <Highlighted text={m.content} quotes={[e.quote]} /> : e.quote ?? "Text not recorded"}</li>;
            })}</ul>
          )}
        </div>
        <Facts rows={[
          ["Decision", s.decision], ["Model", s.modelId ? modelLabel(s.modelId) : null], ["Time taken", num(s.latencyMs, " ms")],
          ["Tokens in", num(s.tokens?.input ?? null)], ["Tokens out", num(s.tokens?.output ?? null)], ["Tokens cached", num(s.tokens?.cached ?? null)],
          ["Cost", s.costInr === null ? null : `₹${s.costInr}`], ["Retries", num(s.retries)], ["Billing operation", s.billingOperationId], ["At", s.at],
        ]} />
      </div>
    </Panel>
  );
}
