"use client";
// Plays back what was recorded. It never calls a model, and a gap in the record is shown as a gap.
import { useEffect, useMemo, useRef, useState } from "react";
import { ChevronLeft, ChevronRight, Pause, Play } from "lucide-react";
import { finalFromScore, hasStepRecords, isRecorded, jumpTargets, memoriesByIds, traceFor, type JumpTarget } from "@/lib/memory-lab/replay";
import type { EvalCase, StageId } from "@/lib/memory-lab/contract";
import { STAGE_LABEL } from "@/lib/memory-lab/labels";
import { CaseLinks, CasePicker, FailureSummary, selectedCase } from "../_ui/case";
import { LabShell, useLabNav, type LabView } from "../_ui/shell";
import { Highlighted, Note, Panel, StatusBadge, buttonClass } from "../_ui/ui";
import { MemoryPanel, type Shown } from "./memory-panel";

const TOGGLES: [keyof Shown, string][] = [
  ["changes", "Memory changes"], ["rejected", "Refused proposals"], ["retrieved", "Retrieved memories"], ["evidence", "Original evidence"],
];

export function ReplayClient({ view }: { view: LabView }) {
  const nav = useLabNav(view.params);
  const c = selectedCase(view);
  return (
    <LabShell view={view} slug="replay" intro="Step through a recorded conversation and see what the memory did after each message. Nothing here calls a model.">
      {!c ? <Note>This run has no conversations for this client.</Note> : (
        <div className="space-y-4">
          <CasePicker view={view} current={c} onPick={(id) => nav.set({ case: id, message: null })} />
          {c.messages === null || c.messages.length === 0
            ? <><Note tone="warn" title="This conversation can't be replayed">The result file holds the grade but not the messages.</Note>
                <Panel title="What went wrong" action={<CaseLinks c={c} skip="replay" />}><FailureSummary c={c} /></Panel></>
            : <Player key={c.id} c={c} view={view} />}
        </div>
      )}
    </LabShell>
  );
}

function Player({ c, view }: { c: EvalCase; view: LabView }) {
  const nav = useLabNav(view.params);
  const messages = c.messages!;
  const [at, setAt] = useState(() => Math.max(0, messages.findIndex((m) => m.id === view.params.message)));
  const [playing, setPlaying] = useState(false);
  const [shown, setShown] = useState<Shown>({ changes: true, rejected: true, retrieved: true, evidence: true });
  const active = useRef<HTMLButtonElement>(null);
  const jumps = useMemo(() => jumpTargets(c), [c]);
  const message = messages[at];
  const trace = traceFor(c, message.id);
  const last = at === messages.length - 1;

  useEffect(() => {
    if (!playing) return;
    if (last) { setPlaying(false); return; }
    const t = setTimeout(() => setAt((i) => i + 1), 1500);
    return () => clearTimeout(t);
  }, [playing, at, last]);
  useEffect(() => { active.current?.scrollIntoView({ block: "nearest" }); }, [at]);

  const go = (i: number) => { setPlaying(false); setAt(i); };
  const jump = (t: JumpTarget | null) => t && go(messages.findIndex((m) => m.id === t.messageId));
  const quotes = shown.evidence
    ? (c.memories ?? []).flatMap((m) => m.evidence).filter((e) => e.messageId === message.id).map((e) => e.quote) : [];

  return (
    <>
      <div className="space-y-3 rounded-card border border-border bg-white p-3">
        <div className="flex flex-wrap items-center gap-2">
          <button type="button" className={buttonClass} disabled={at === 0} onClick={() => go(at - 1)}><ChevronLeft size={16} aria-hidden /> Back</button>
          <button type="button" className={buttonClass} onClick={() => { if (last) setAt(0); setPlaying(!playing); }}>
            {playing ? <><Pause size={16} aria-hidden /> Pause</> : <><Play size={16} aria-hidden /> Play</>}
          </button>
          <button type="button" className={buttonClass} disabled={last} onClick={() => go(at + 1)}>Forward <ChevronRight size={16} aria-hidden /></button>
          <span className="mx-1 text-sm tabular-nums text-ink-secondary" data-testid="position">Message {at + 1} of {messages.length}</span>
          {([["failure", "Go to failure"], ["correction", "Go to correction"], ["unsafe", "Go to unsafe memory"]] as const).map(([k, label]) => (
            <button key={k} type="button" className={buttonClass} disabled={!jumps[k]} onClick={() => jump(jumps[k])}
              title={!jumps[k] ? "None is recorded in this conversation" : jumps[k]!.basis === "evidence" ? "Goes to the message quoted as evidence. The exact step was not recorded." : undefined}>
              {label}
            </button>
          ))}
        </div>
        <input type="range" aria-label="Position in the conversation" min={0} max={messages.length - 1} value={at} onChange={(e) => go(Number(e.target.value))} className="w-full accent-primary" />
        <div className="flex flex-wrap gap-x-4 gap-y-1">
          {TOGGLES.map(([k, label]) => (
            <label key={k} className="flex items-center gap-1.5 text-sm text-ink-secondary">
              <input type="checkbox" className="accent-primary" checked={shown[k]} onChange={(e) => setShown({ ...shown, [k]: e.target.checked })} />{label}
            </label>
          ))}
        </div>
      </div>

      <div className="grid gap-4 lg:grid-cols-[1fr_1fr_1.1fr]">
        <Panel title="Conversation">
          <ol className="max-h-[36rem] space-y-2 overflow-y-auto pr-1">
            {messages.map((m, i) => (
              <li key={m.id} className={m.role === "user" ? "pr-6" : "pl-6"}>
                <button type="button" ref={i === at ? active : undefined} onClick={() => go(i)} aria-current={i === at ? "step" : undefined}
                  className={`w-full rounded-lg border p-2.5 text-left text-sm ${i === at ? "border-primary ring-2 ring-primary/30" : "border-border-subtle"} ${m.role === "user" ? "bg-white" : "bg-primary-light"} ${i > at ? "opacity-50" : ""}`}>
                  <span className="block text-xs font-semibold text-ink-secondary">{{ user: "User", assistant: "Assistant", system: "System" }[m.role]}</span>
                  <span className="whitespace-pre-wrap break-words text-ink">{i === at ? <Highlighted text={m.content} quotes={quotes} /> : m.content}</span>
                </button>
              </li>
            ))}
          </ol>
        </Panel>

        <Panel title="What the system did" action={<CaseLinks c={c} messageId={message.id} skip="replay" />}>
          {!trace || !trace.stages.some(isRecorded)
            ? <Note tone="warn" title="Not recorded for this message">The steps for this message can&apos;t be reconstructed{hasStepRecords(c) ? "." : ", and this file records none for the whole conversation."}</Note>
            : <ol className="space-y-1">{trace.stages.filter(isRecorded).map((s) => (
                <li key={s.stage}>
                  <button type="button" onClick={() => nav.open("traces", { case: c.id, message: message.id, stage: s.stage })} className="w-full rounded-lg p-2 text-left hover:bg-surface-mid">
                    <span className="flex items-center justify-between gap-2 text-sm font-medium text-ink">{STAGE_LABEL[s.stage as StageId]}<StatusBadge status={s.status} /></span>
                    {s.summary && <span className="mt-0.5 block text-sm text-ink-secondary">{s.summary}</span>}
                  </button>
                </li>
              ))}</ol>}
        </Panel>

        <MemoryPanel c={c} trace={trace} shown={shown} before={memoriesByIds(c, trace?.memoryBefore ?? null)}
          after={memoriesByIds(c, trace?.memoryAfter ?? null)} final={finalFromScore(c)} />
      </div>
      <Panel title="What went wrong"><FailureSummary c={c} /></Panel>
    </>
  );
}
