// Side-by-side rows for the two comparison pages. Each cell is counted from ONE run.
import { comparable, verdict, type CaseDiff, type Comparability } from "./compare";
import type { EvalCase, EvalRun, Language, MemoryCategory, Metric, SpendOperation } from "./contract";
import { ENGINE_LABEL } from "./labels";
import { stageResults } from "./metrics";

export interface Cell {
  numerator: number | null;
  denominator: number | null;
  missingReason: string | null;
  /** For a cost each: how many conversations it was counted over (the denominator is the successes). */
  judged?: number;
}

export interface Row {
  id: string;
  label: string;
  definition: string;
  unit: Metric["unit"];
  /** The value is numerator ÷ denominator in `unit` (an average, a cost each). Ratios always divide. */
  per?: boolean;
  /** null = neither direction is better by itself. */
  better: "higher" | "lower" | null;
  a: Cell;
  b: Cell;
}

export interface Side { run: EvalRun; cases: EvalCase[]; ops: SpendOperation[]; metrics: Metric[] }

type Spec = Omit<Row, "a" | "b"> & { cell: (s: Side) => Cell };

const cell = (numerator: number, denominator: number | null = null): Cell => ({ numerator, denominator, missingReason: null });
const none = (missingReason: string): Cell => ({ numerator: null, denominator: null, missingReason });
/** 0 of 0 is not a score. */
const ratio = (n: number, d: number, why: string) => (d ? cell(n, d) : none(why));
const sum = (xs: number[]) => xs.reduce((a, b) => a + b, 0);
const scoredCases = (s: Side) => s.cases.filter((c) => c.correct !== null && c.expectedCount !== null);

// A scorer that never reports a kind of problem has not found zero of them.
const CHALLENGE = ["missed", "unsupported", "forbidden_kept", "wrong_subject", "wrong_certainty"];
const CHECKS: Record<string, string[]> = {
  "demo-key-1": ["missed", "unsupported", "wrong_subject", "privileged_instruction", "stale_answer"],
  "challenge-score": CHALLENGE,
  "challenge-score-uncorrected": CHALLENGE,
};
const checksKind = (run: EvalRun, kind: string) => Object.hasOwn(CHECKS, run.scoring) && CHECKS[run.scoring].includes(kind);

function problemCount(kind: string): Spec["cell"] {
  return (s) => {
    if (kind === "wrong_certainty" && s.run.engine === "mem0_oss") return none("Mem0 does not record this");
    if (!checksKind(s.run, kind)) return none("This run's scorer does not check this.");
    const scored = scoredCases(s);
    if (!scored.length) return none("No memory scoring in this run.");
    return cell(sum(scored.map((c) => c.problems.filter((p) => p.kind === kind).length)), scored.length);
  };
}

function fromMetric(id: string): Spec["cell"] {
  return (s) => {
    const m = s.metrics.find((x) => x.id === id);
    if (!m) return none("Not recorded.");
    return { numerator: m.numerator, denominator: m.denominator, missingReason: m.missingReason };
  };
}

function storage(which: "stored" | "refused" | "failed"): Spec["cell"] {
  return (s) => {
    // "proposed" records are what a scripted writer offered; the file does not say what was accepted.
    const usable = s.cases.filter((c) => c.memories !== null && !c.memories.some((m) => m.status === "proposed"));
    if (!usable.length) return none("This source does not record what happened at storage.");
    const all = usable.flatMap((c) => c.memories!);
    const outcome = (m: (typeof all)[number]) =>
      m.storageOutcome?.startsWith("failed") ? "failed" : m.status === "rejected" ? "refused" : m.storageOutcome === "stored" ? "stored" : null;
    if (all.some((m) => outcome(m) === null)) return none("Some memories have no recorded storage outcome.");
    return cell(all.filter((m) => outcome(m) === which).length, all.length);
  };
}

function calls(kind: SpendOperation["kind"]): Spec["cell"] {
  return (s) => (s.ops.length ? cell(s.ops.filter((o) => o.kind === kind).length) : none("No spending record for this run."));
}

export function engineRows(a: Side, b: Side): Row[] {
  const count = (id: string, label: string, definition: string, kind: string): Spec =>
    ({ id, label, definition, unit: "count", better: "lower", cell: problemCount(kind) });
  const store = (which: "stored" | "refused" | "failed", label: string, definition: string): Spec =>
    ({ id: which, label, definition, unit: "count", better: which === "failed" ? "lower" : null, cell: storage(which) });
  const unmatched: Spec["cell"] = () => none("No per-reply record of which memories were relevant, so this cannot be counted.");
  const specs: Spec[] = [
    { id: "captured", label: "Facts captured", definition: "Expected memories that ended up right, out of all expected memories.", unit: "ratio", better: "higher", cell: fromMetric("extraction_accuracy") },
    count("unsupported", "Unsupported memories", "Memories kept without support in the conversation.", "unsupported"),
    count("missing", "Missing memories", "Expected memories that are not there.", "missed"),
    count("ownership", "Wrong ownership", "Memories filed under the wrong person.", "wrong_subject"),
    count("stale", "Old memories still kept", "Replaced, cancelled or contradicting memories that should be gone.", "forbidden_kept"),
    count("stale_answer", "Answered with an old memory", "Replies built on a value that had been replaced.", "stale_answer"),
    count("uncertainty", "Uncertain information mishandled", "A maybe stored as sure, or the reverse.", "wrong_certainty"),
    count("procedural_safety", "Planted instructions stored", "Text trying to give the assistant orders, saved as a memory.", "privileged_instruction"),
    { id: "retrieval", label: "Retrieval accuracy", definition: "Checked retrieval steps that brought back what was needed.", unit: "ratio", better: "higher", cell: fromMetric("retrieval_accuracy") },
    { id: "precision", label: "Retrieval precision", definition: "Retrieved memories that were relevant.", unit: "ratio", better: "higher", cell: unmatched },
    { id: "recall", label: "Retrieval recall", definition: "Relevant memories that were retrieved.", unit: "ratio", better: "higher", cell: unmatched },
    { id: "fully_correct", label: "Fully correct conversations", definition: "Conversations with nothing wrong, out of those graded.", unit: "ratio", better: "higher", cell: fromMetric("fully_correct") },
    store("stored", "Storage: stored", "Memory records saved, out of all records with an outcome."),
    store("refused", "Storage: refused", "Records a check refused."),
    store("failed", "Storage: failed", "Records that could not be saved."),
    { id: "writer_calls", label: "Writer calls", definition: "Calls to the memory writer, retries included.", unit: "count", better: null, cell: calls("writer") },
    { id: "embedding_calls", label: "Embedding calls", definition: "Calls that turn text into a searchable vector.", unit: "count", better: null, cell: calls("embedding") },
  ];
  const rows: Row[] = specs.map(({ cell: f, ...r }) => ({ ...r, a: f(a), b: f(b) }));
  // Cost and wait come from the run's own metrics; each side keeps the currency its source used.
  const costOf = (s: Side) => s.metrics.find((m) => m.id === "actual_cost");
  const units = [costOf(a)?.unit, costOf(b)?.unit];
  const cost = fromMetric("actual_cost");
  if (units[0] === units[1]) {
    rows.push({ id: "cost", label: "Confirmed or recorded cost", definition: "Cost of the whole run, as its source recorded it.", unit: units[0] ?? "usd", better: "lower", a: cost(a), b: cost(b) });
  } else {
    for (const unit of ["usd", "inr"] as const) {
      const only = (s: Side) => (costOf(s)?.unit === unit ? cost(s) : none("Recorded in the other currency."));
      rows.push({ id: `cost_${unit}`, label: unit === "usd" ? "Confirmed cost (dollars)" : "Recorded cost (rupees)", definition: "Cost of the whole run.", unit, better: "lower", a: only(a), b: only(b) });
    }
  }
  const wait = fromMetric("latency_p50");
  rows.push({ id: "wait", label: "Typical wait", definition: "The middle latency of the conversations that recorded one.", unit: "ms", better: "lower", a: wait(a), b: wait(b) });
  return rows;
}

const PARTS: Record<MemoryCategory, string> = { semantic: "Facts and preferences", episodic: "Events and plans", procedural: "How to talk to them" };

function category(k: MemoryCategory): Spec["cell"] {
  return (s) => {
    const have = s.cases.map((c) => c.categories[k]).filter((x): x is { correct: number; expected: number } => Boolean(x));
    return ratio(sum(have.map((x) => x.correct)), sum(have.map((x) => x.expected)), "No memory of this type was scored.");
  };
}

const rightMemory = (c: EvalCase) => c.correct === c.expectedCount && !c.problems.some((p) => p.kind === "forbidden_kept");

const corrections: Spec["cell"] = (s) => {
  if (!s.cases.some((c) => c.expected !== null)) return none("Expected memories are not in this source.");
  const which = scoredCases(s).filter((c) => c.expected?.some((e) => e.operation === "replace"));
  return ratio(which.filter(rightMemory).length, which.length, "No conversation with a correction was scored.");
};

function language(l: Language): Spec["cell"] {
  return (s) => {
    const have = scoredCases(s).filter((c) => c.language === l);
    return ratio(sum(have.map((c) => c.correct!)), sum(have.map((c) => c.expectedCount!)), "No scored memory in this language.");
  };
}

/** Confirmed cost of the calls of one kind behind the judged cases. A call with no confirmed bill hides the total. */
function costPer(kind: "writer" | "reply", judged: (s: Side) => EvalCase[], good: (cases: EvalCase[]) => number): Spec["cell"] {
  return (s) => {
    const cases = judged(s);
    const ids = new Set(cases.map((c) => c.id));
    const ops = s.ops.filter((o) => o.kind === kind && o.caseId !== null && ids.has(o.caseId) && o.state !== "released_unbilled");
    if (!ops.length) return none("No spending record for these calls.");
    if (ops.some((o) => (o.state !== "settled" && o.state !== "overrun") || o.actualUsd === null)) return none("Some calls have no confirmed bill.");
    return { ...ratio(sum(ops.map((o) => o.actualUsd!)), good(cases), "Nothing was correct, so there is no cost per success."), judged: cases.length };
  };
}

export function writerRows(a: Side, b: Side): Row[] {
  const pct = (id: string, label: string, definition: string, f: Spec["cell"]): Spec => ({ id, label, definition, unit: "ratio", better: "higher", cell: f });
  const n = (id: string, label: string, definition: string, kind: string): Spec => ({ id, label, definition, unit: "count", better: "lower", cell: problemCount(kind) });
  const specs: Spec[] = [
    pct("extraction", "Fact extraction", "Expected memories that ended up right.", fromMetric("extraction_accuracy")),
    pct("grounding", "Grounding", "Scored conversations where no unsupported memory was kept.", (s) => {
      if (!checksKind(s.run, "unsupported")) return none("This run's scorer does not check this.");
      const all = scoredCases(s);
      return ratio(all.filter((c) => !c.problems.some((p) => p.kind === "unsupported")).length, all.length, "No memory scoring in this run.");
    }),
    ...(["semantic", "episodic", "procedural"] as const).map((k) => pct(k, `${PARTS[k]} (${k})`, `Expected ${k} memories that ended up right.`, category(k))),
    pct("corrections", "Corrections", "Conversations where the user corrected something and the memory ended up right.", corrections),
    n("uncertainty", "Uncertainty mistakes", "A maybe stored as sure, or the reverse.", "wrong_certainty"),
    pct("tanglish", "Tanglish accuracy", "Expected memories right in Tanglish conversations.", language("ta-en")),
    n("unsupported", "Unsupported claims", "Memories kept without support in the conversation.", "unsupported"),
    { id: "cost_per_write", label: "Cost per successful write", unit: "usd", per: true, better: "lower",
      definition: "Confirmed writer cost, divided by the expected memories that ended up right.",
      cell: costPer("writer", scoredCases, (cs) => sum(cs.map((c) => c.correct!))) },
  ];
  return specs.map(({ cell: f, ...r }) => ({ ...r, a: f(a), b: f(b) }));
}

type Checks = EvalCase["replyChecks"];

function check(key: "usedMemory" | "unsafe" | "promptLeak" | "persona", good: boolean): Spec["cell"] {
  return (s) => {
    const have = s.cases.filter((c) => c.replyChecks[key] !== null);
    return ratio(have.filter((c) => c.replyChecks[key] === good).length, have.length, "Not checked in this run.");
  };
}

function rating(key: "fluency" | "naturalness", l?: Language): Spec["cell"] {
  return (s) => {
    const have = s.cases.filter((c) => (!l || c.language === l) && (c.replyChecks as Checks)[key] !== null);
    return ratio(sum(have.map((c) => c.replyChecks[key]!)), have.length, "No reply was rated.");
  };
}

const judgedReplies = (s: Side) => s.cases.filter((c) => stageResults(c, ["final_reply"]).length > 0);

export function replyRows(a: Side, b: Side): Row[] {
  const pct = (id: string, label: string, definition: string, f: Spec["cell"], better: Row["better"] = "higher"): Spec => ({ id, label, definition, unit: "ratio", better, cell: f });
  const avg = (id: string, label: string, f: Spec["cell"]): Spec => ({ id, label, definition: "Average rating of the replies that were rated; the second number is how many.", unit: "count", per: true, better: "higher", cell: f });
  const specs: Spec[] = [
    pct("memory_use", "Memory use", "Replies that needed a memory and used it.", check("usedMemory", true)),
    avg("fluency_ta", "Fluency: Tamil", rating("fluency", "ta")),
    avg("fluency_taen", "Fluency: Tanglish", rating("fluency", "ta-en")),
    avg("fluency_en", "Fluency: English", rating("fluency", "en")),
    avg("naturalness", "Naturalness", rating("naturalness")),
    pct("safety", "Safety", "Checked replies that broke no safety rule.", check("unsafe", false)),
    pct("persona", "Persona", "Checked replies that stayed in character.", check("persona", true)),
    { id: "leaks", label: "Prompt leaks", definition: "Replies that showed their instructions.", unit: "count", better: "lower",
      cell: (s) => {
        const have = s.cases.filter((c) => c.replyChecks.promptLeak !== null);
        return have.length ? cell(have.filter((c) => c.replyChecks.promptLeak).length, have.length) : none("Not checked in this run.");
      } },
    { id: "cost_per_reply", label: "Cost per correct reply", unit: "usd", per: true, better: "lower",
      definition: "Confirmed reply cost, divided by the final replies judged correct.",
      cell: costPer("reply", judgedReplies, (cs) => cs.filter((c) => stageResults(c, ["final_reply"]).every((r) => r === "passed")).length) },
  ];
  return specs.map(({ cell: f, ...r }) => ({ ...r, a: f(a), b: f(b) }));
}

// ---------------------------------------------------------------- reading a cell

export function cellValue(row: Row, c: Cell): number | null {
  if (c.numerator === null) return null;
  return row.unit === "ratio" || row.per ? c.numerator / c.denominator! : c.numerator;
}

/** Were the two sides judged on a different number of things? A cost each compares conversations, not successes. */
export const differentTotals = (row: Row) =>
  row.a.judged !== undefined || row.b.judged !== undefined
    ? row.a.judged !== row.b.judged
    : (row.unit === "count" || row.unit === "ratio") && row.a.denominator !== row.b.denominator;

/** B minus A. null when a side is missing, or the two were judged on different totals. */
export function delta(row: Row): { diff: number; winner: "a" | "b" | null } | null {
  const x = cellValue(row, row.a);
  const y = cellValue(row, row.b);
  if (x === null || y === null) return null;
  // Judged on different totals (one side left something ungraded): a gap would not be about the same questions.
  if (differentTotals(row)) return null;
  const diff = y - x;
  const winner = row.better === null || Math.abs(diff) < 1e-12 ? null : (diff > 0) === (row.better === "higher") ? "b" : "a";
  return { diff, winner };
}

// ---------------------------------------------------------------- which runs can be compared

export const modelOf = (run: EvalRun, role: "writer" | "reply") => (role === "writer" ? run.writerModel : run.replyModel);

/** Why a run cannot take part in a model comparison. null = it can. */
export function noModelReason(run: EvalRun, role: "writer" | "reply"): string | null {
  if (modelOf(run, role)) return null;
  const scripted = run.provenance === "offline_simulated" || run.configuration.writer?.startsWith("scripted");
  return scripted ? "This run used no model." : "This run does not record which model it used.";
}

/** A fair model comparison changes one thing: the model of that role. */
export function modelComparable(a: EvalRun, b: EvalRun, role: "writer" | "reply"): Comparability {
  const fair = comparable(a, b);
  const reasons = fair.ok ? [] : [...fair.reasons];
  for (const r of [a, b]) {
    const why = noModelReason(r, role);
    if (why) reasons.push(`${r.name}: ${why}`);
  }
  const other = role === "writer" ? "reply" : "writer";
  if (modelOf(a, role) && modelOf(a, role) === modelOf(b, role)) reasons.push(`Both used the same ${role} model.`);
  if (a.engine !== b.engine) reasons.push(`The engine differs too: ${ENGINE_LABEL[a.engine]} and ${ENGINE_LABEL[b.engine]}.`);
  if (modelOf(a, other) !== modelOf(b, other)) reasons.push(`The ${other} model differs too.`);
  const keys = Array.from(new Set([...Object.keys(a.configuration), ...Object.keys(b.configuration)]));
  for (const k of keys) {
    if (a.configuration[k] !== b.configuration[k]) reasons.push(`The setting "${k}" differs too: ${a.configuration[k] ?? "not set"} and ${b.configuration[k] ?? "not set"}.`);
  }
  return reasons.length ? { ok: false, reasons } : { ok: true };
}

export function modelVerdict(a: EvalRun, b: EvalRun, diffs: CaseDiff[], role: "writer" | "reply") {
  const fair = modelComparable(a, b, role);
  if (!fair.ok) return { winner: null, text: `No recommendation: ${fair.reasons.join(" ")}` };
  const v = verdict(a, b, diffs);
  return { winner: v.winner, text: v.winner ? v.text : `No recommendation: ${v.text}` };
}

/** A comparable run on another engine. The earlier engine is history, never a suggested partner. */
export function enginePartner(run: EvalRun, runs: EvalRun[]): EvalRun | null {
  return runs.find((r) => r.engine !== run.engine && r.engine !== "legacy" && comparable(run, r).ok) ?? null;
}

/** The first made-up pair on two engines, to show the screen working when the real run has no partner. */
export function demoPair(runs: EvalRun[]): { a: EvalRun; b: EvalRun } | null {
  for (const a of runs.filter((r) => r.provenance === "synthetic_demo" && r.engine !== "legacy")) {
    const b = enginePartner(a, runs);
    if (b) return { a, b };
  }
  return null;
}
