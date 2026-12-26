// Explains where a case first went wrong, from recorded evidence only. No model is asked, and the same input always
// gives the same answer. The first failed stage is the cause; anything after it is a consequence, not a second cause.
//
// Worked example: the user says "I moved from Chennai to Bangalore". The writer, checks and storage are recorded as
// passed, retrieval is recorded as failed, and the reply says Chennai. Cause: retrieval. The wrong reply is downstream,
// so the reply model is not blamed.

import {
  MEM0_STAGES, NINAI_STAGES,
  type Attribution, type Engine, type EvalCase, type StageEvent, type StageId,
} from "./contract";
import { STAGE_LABEL } from "./labels";

export function stagesFor(engine: Engine): readonly StageId[] {
  return engine === "mem0_oss" ? MEM0_STAGES : NINAI_STAGES;
}

const label = (s: StageId) => STAGE_LABEL[s];

function firstFailure(stages: StageEvent[], order: readonly StageId[]) {
  const byStage = new Map(stages.map((e) => [e.stage, e]));
  const at = order.findIndex((s) => byStage.get(s)?.status === "failed");
  if (at < 0) return null;
  const event = byStage.get(order[at])!;
  const unseenBefore = order.slice(0, at).filter((s) => {
    const status = byStage.get(s)?.status;
    return status === undefined || status === "not_instrumented";
  });
  const downstream = order.slice(at + 1).filter((s) => {
    const status = byStage.get(s)?.status;
    return status === "failed" || status === "warning";
  });
  return { event, unseenBefore, downstream };
}

function describe(event: StageEvent): string {
  return event.rejectionReason ?? event.error ?? event.summary ?? "The record marks this step as failed.";
}

const sameText = (a: string, b: string) => a.trim().toLowerCase() === b.trim().toLowerCase();

/** null = the case passed or was never evaluated, so there is no failure to explain. */
export function attributeFailure(c: EvalCase): Attribution | null {
  if (c.grade === "passed" || c.grade === "not_evaluated") return null;
  const order = stagesFor(c.engine);

  // 1. Per-message records, oldest message first: the earliest recorded failure wins.
  const traces = c.traces ?? [];
  const found = traces
    .map((t) => ({ trace: t, hit: firstFailure(t.stages, order) }))
    .filter((x) => x.hit !== null);
  if (found.length > 0) {
    const { trace, hit } = found[0];
    const later = found.slice(1).flatMap((x) => [x.hit!.event.stage, ...x.hit!.downstream]);
    const sure = hit!.unseenBefore.length === 0;
    return {
      stage: hit!.event.stage,
      between: null,
      confidence: sure ? "confirmed" : "suspected",
      explanation:
        `${label(hit!.event.stage)} is the first step recorded as failed. ${describe(hit!.event)}` +
        (sure ? "" : ` Earlier steps were not recorded (${hit!.unseenBefore.map(label).join(", ")}), so the cause could be before it.`),
      evidence: [`Message ${trace.messageId}: ${label(hit!.event.stage)} recorded as failed.`],
      downstream: order.filter((s) => s !== hit!.event.stage && [...hit!.downstream, ...later].includes(s)),
    };
  }

  // 2. A record for the case as a whole.
  const whole = firstFailure(c.caseStages, order);
  if (whole) {
    const sure = whole.unseenBefore.length === 0;
    return {
      stage: whole.event.stage,
      between: null,
      confidence: sure ? "confirmed" : "suspected",
      explanation:
        `${label(whole.event.stage)} is the first step recorded as failed for this case. ${describe(whole.event)}` +
        (sure ? "" : ` Not recorded before it: ${whole.unseenBefore.map(label).join(", ")}.`),
      evidence: [`${label(whole.event.stage)} is marked failed in the result file.`],
      downstream: whole.downstream,
    };
  }

  // 3. No failed step on record, but the proposals and the final result bracket the loss.
  const proposals = (c.memories ?? []).filter((m) => m.status === "proposed");
  const missed = c.problems.filter((p) => p.kind === "missed");
  const kept = c.problems.filter((p) => p.kind === "forbidden_kept" || p.kind === "unsupported");
  if (c.engine === "ninai" && proposals.length > 0 && missed.length > 0) {
    const proposed = missed.filter((p) => proposals.some((m) => sameText(m.text, p.text)));
    if (proposed.length === missed.length) {
      return {
        stage: null,
        between: ["proposals", "storage"],
        confidence: "suspected",
        explanation:
          `The writer did propose ${proposed.length === 1 ? "the missing memory" : `all ${proposed.length} missing memories`}, ` +
          "so the loss came after it: in the checks, the correction step or the merge. The file does not say which.",
        evidence: proposed.map((p) => `Proposed, but not in the final memory: ${p.text}`),
        downstream: [],
      };
    }
    if (proposed.length === 0) {
      return {
        stage: "proposals",
        between: null,
        confidence: "suspected",
        explanation: "The missing memory is not among the recorded proposals, so it was lost at or before the writer.",
        evidence: missed.map((p) => `Expected, never proposed: ${p.text}`),
        downstream: [],
      };
    }
  }
  if (c.engine === "ninai" && proposals.length > 0 && kept.length > 0) {
    const letThrough = kept.filter((p) => proposals.some((m) => sameText(m.text, p.text)));
    if (letThrough.length > 0) {
      return {
        stage: null,
        between: ["proposals", "conflict_reconciliation"],
        confidence: "suspected",
        explanation: "A proposal that should have been refused was kept. One of the checks let it through; the file does not say which.",
        evidence: Array.from(new Set(letThrough.map((p) => `Kept, but should not be: ${p.text}`))),
        downstream: [],
      };
    }
  }
  return {
    stage: null,
    between: null,
    confidence: "insufficient_evidence",
    explanation: "The case failed, but the file records no step-by-step evidence, so no cause can be named.",
    evidence: c.problems.map((p) => `${p.kind.replaceAll("_", " ")}: ${p.text}`),
    downstream: [],
  };
}
