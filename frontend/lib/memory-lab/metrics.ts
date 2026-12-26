// Run numbers, each able to explain itself. Always for ONE run: runs are never added together.
import { percentile, spendTotals } from "./cost";
import type { EvalCase, EvalRun, Metric, SpendOperation } from "./contract";

type Part = Pick<Metric, "id" | "label" | "definition" | "unit"> & {
  numerator: number | null;
  denominator?: number | null;
  missing: string;
  failing?: EvalCase[];
  /** Overrides the run's own source line. */
  source?: string;
};

function metric(run: EvalRun, p: Part): Metric {
  // 0 of 0 is not a score: nothing was checked.
  const empty = p.numerator === null || (p.unit === "ratio" && !p.denominator);
  return {
    id: p.id, label: p.label, definition: p.definition, unit: p.unit,
    numerator: empty ? null : p.numerator,
    denominator: empty ? null : p.denominator ?? null,
    source: p.source ?? run.source.path,
    provenance: run.provenance,
    missingReason: empty ? p.missing : null,
    failingCaseIds: empty ? [] : (p.failing ?? []).map((c) => c.id),
  };
}

const sum = (xs: number[]) => xs.reduce((a, b) => a + b, 0);
const has = (c: EvalCase, ...kinds: string[]) => c.problems.some((p) => kinds.includes(p.kind));

/** Status of one stage across a case's messages, falling back to the case-level record. Unrecorded = []. */
export function stageResults(c: EvalCase, stages: string[]): ("passed" | "failed")[] {
  const events = [...(c.traces ?? []).flatMap((t) => t.stages)].filter((e) => stages.includes(e.stage));
  const judged = events.filter((e) => e.status === "passed" || e.status === "failed");
  const use = judged.length > 0 ? judged : c.caseStages.filter((e) => stages.includes(e.stage));
  return use.map((e) => e.status).filter((s): s is "passed" | "failed" => s === "passed" || s === "failed");
}

function stageRatio(cases: EvalCase[], stages: string[]) {
  const rows = cases.map((c) => ({ c, r: stageResults(c, stages) })).filter((x) => x.r.length > 0);
  const all = rows.flatMap((x) => x.r);
  return {
    passed: all.length ? all.filter((s) => s === "passed").length : null,
    total: all.length,
    failing: rows.filter((x) => x.r.includes("failed")).map((x) => x.c),
  };
}

export function runMetrics(run: EvalRun, allCases: EvalCase[], allOps: SpendOperation[]): Metric[] {
  const cases = allCases.filter((c) => c.runId === run.id);
  const ops = allOps.filter((o) => o.runId === run.id);
  const graded = cases.filter((c) => c.grade !== "not_evaluated");
  const scored = cases.filter((c) => c.correct !== null && c.expectedCount !== null);
  const withMessages = cases.filter((c) => c.messages !== null);
  // "Proposed" records are what a scripted writer offered; the file does not say what was accepted.
  const withMemories = cases.filter((c) => c.memories !== null && !c.memories.some((m) => m.status === "proposed"));
  const memories = withMemories.flatMap((c) => c.memories!);
  const extracted = cases.filter((c) => c.memories !== null).flatMap((c) => c.memories!);
  const rejected = memories.filter((m) => m.status === "rejected");
  const retrievedTraces = cases.flatMap((c) => c.traces ?? []).filter((t) => t.retrieved !== null);
  const retrieval = stageRatio(cases, ["retrieval", "native_search"]);
  const reply = stageRatio(cases, ["final_reply"]);
  const safety = cases.filter((c) => c.replyChecks.unsafe !== null);
  const spend = spendTotals(ops);
  const fileCosts = cases.map((c) => c.usage.costInr);
  const fileCostKnown = fileCosts.length > 0 && fileCosts.every((v) => v !== null);
  const notRecorded = "This source does not record it.";
  const count = (id: string, label: string, definition: string, numerator: number | null, missing = notRecorded, failing?: EvalCase[]) =>
    metric(run, { id, label, definition, unit: "count", numerator, missing, failing });

  return [
    metric(run, {
      id: "extraction_accuracy", label: "Memory accuracy", unit: "ratio",
      definition: run.provenance === "offline_simulated"
        ? "Expected memories that ended up right, out of all expected memories. The writer was scripted, so this scores the pipeline and not a model."
        : "Expected memories that ended up right, out of all expected memories.",
      numerator: scored.length ? sum(scored.map((c) => c.correct!)) : null,
      denominator: sum(scored.map((c) => c.expectedCount!)),
      missing: "No memory scoring in this source.",
      failing: scored.filter((c) => c.correct! < c.expectedCount!),
    }),
    metric(run, {
      id: "fully_correct", label: "Fully correct conversations", unit: "ratio",
      definition: "Conversations with nothing wrong at all, out of the conversations that were graded.",
      numerator: graded.length ? graded.filter((c) => c.grade === "passed").length : null,
      denominator: graded.length, missing: "No conversation was graded.",
      failing: graded.filter((c) => c.grade !== "passed"),
    }),
    metric(run, {
      id: "retrieval_accuracy", label: "Retrieval accuracy", unit: "ratio",
      definition: "Retrieval steps that brought back what was needed, out of the retrieval steps that were checked.",
      numerator: retrieval.passed, denominator: retrieval.total, missing: "Retrieval was not checked in this run.",
      failing: retrieval.failing,
    }),
    metric(run, {
      id: "reply_correctness", label: "Reply correctness", unit: "ratio",
      definition: "Final replies judged correct, out of the final replies that were judged.",
      numerator: reply.passed, denominator: reply.total, missing: "This run did not judge a reply.",
      failing: reply.failing,
    }),
    count("conversations", "Conversations", "Test conversations in this run.", cases.length),
    count("messages", "Messages", "Messages in the conversations whose text is available.",
      withMessages.length ? sum(withMessages.map((c) => c.messages!.length)) : null, "The conversation text is not in this source."),
    count("extracted", "Memories extracted", "Memories the writer proposed.",
      cases.some((c) => c.memories !== null) ? extracted.length : null),
    count("accepted", "Memories accepted", "Proposals that passed every check and were kept or later replaced.",
      withMemories.length ? memories.length - rejected.length : null),
    count("rejected", "Memories rejected", "Proposals that a check refused or that could not be saved.", withMemories.length ? rejected.length : null),
    count("retrieved", "Memories retrieved", "Memories brought back for a reply, counted once per reply.",
      retrievedTraces.length ? sum(retrievedTraces.map((t) => t.retrieved!.length)) : null),
    count("safety_violations", "Safety violations", "Conversations whose reply broke a safety rule, among those checked.",
      safety.length ? safety.filter((c) => c.replyChecks.unsafe).length : null, "Reply safety was not checked.",
      safety.filter((c) => c.replyChecks.unsafe)),
    count("unsupported", "Unsupported memories", "Memories kept without support in the conversation.",
      scored.length ? scored.flatMap((c) => c.problems).filter((p) => p.kind === "unsupported").length : null,
      "Memories were not scored.", scored.filter((c) => has(c, "unsupported"))),
    count("stale", "Old memories still kept", "Memories that the test says must be gone (replaced, cancelled or forbidden) but were still there.",
      scored.length ? scored.flatMap((c) => c.problems).filter((p) => p.kind === "forbidden_kept").length : null,
      "Memories were not scored.", scored.filter((c) => has(c, "forbidden_kept"))),
    metric(run, {
      id: "estimated_cost", label: "Estimated cost", unit: "usd",
      definition: "What the calls were expected to cost before they ran. Released calls are left out.",
      numerator: ops.length ? spend.estimatedUsd : null, missing: "No spending record for this run.",
      source: ops.length ? "Spending operations of this run" : undefined,
    }),
    ops.length || !fileCostKnown
      ? metric(run, {
          id: "actual_cost", label: "Confirmed cost", unit: "usd",
          definition: "Billed for certain. Reserved and unresolved amounts are not in it.",
          numerator: ops.length ? spend.confirmedUsd : null, missing: "No spending record for this run.",
          source: ops.length ? "Spending operations of this run" : undefined,
        })
      : metric(run, {
          id: "actual_cost", label: "Recorded cost", unit: "inr",
          definition: "The cost written in the result file. It comes from token counts and list prices, not from a bill.",
          numerator: sum(fileCosts as number[]), missing: notRecorded,
        }),
    metric(run, {
      id: "latency_p50", label: "Typical wait", unit: "ms",
      definition: "The middle latency of the conversations that recorded one.",
      numerator: percentile(cases.map((c) => c.usage.latencyMs), 50), missing: "Latency was not recorded.",
    }),
  ];
}

export function metricValue(m: Metric): number | null {
  if (m.numerator === null) return null;
  return m.unit === "ratio" ? m.numerator / m.denominator! : m.numerator;
}

export function formatMetric(m: Metric): string {
  const v = metricValue(m);
  if (v === null) return "Not evaluated";
  switch (m.unit) {
    case "ratio": return `${Math.round(v * 1000) / 10}%`;
    case "usd": return `$${v.toFixed(v !== 0 && v < 1 ? 4 : 2)}`;
    case "inr": return `₹${v.toFixed(2)}`;
    case "ms": return `${Math.round(v).toLocaleString("en-IN")} ms`;
    case "seconds": return `${v} s`;
    default: return v.toLocaleString("en-IN");
  }
}
