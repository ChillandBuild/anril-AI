// Side by side, only when it is fair: the same questions and the same scorer, both finished.
import type { EvalCase, EvalRun } from "./contract";

export type Comparability = { ok: true } | { ok: false; reasons: string[] };

export function comparable(a: EvalRun, b: EvalRun): Comparability {
  const reasons: string[] = [];
  if (a.id === b.id) reasons.push("Both sides are the same run.");
  if (!a.datasetFingerprint || !b.datasetFingerprint) reasons.push("One run does not say which questions it used.");
  else if (a.datasetFingerprint !== b.datasetFingerprint) reasons.push(`Different questions: ${a.dataset} and ${b.dataset}.`);
  if (a.scoring !== b.scoring) reasons.push(`Different scoring: ${a.scoring} and ${b.scoring}.`);
  if (a.provenance !== b.provenance) reasons.push("One is measured differently from the other (simulated, real or demo data).");
  for (const r of [a, b]) if (r.status !== "completed") reasons.push(`${r.name} did not finish${r.statusReason ? `: ${r.statusReason}` : "."}`);
  return reasons.length ? { ok: false, reasons } : { ok: true };
}

export type DiffKind = "both_correct" | "only_a" | "only_b" | "both_incorrect" | "different_acceptable" | "insufficient";

export const sourceCaseId = (c: EvalCase) => c.id.slice(c.runId.length + 1);

export interface CaseDiff { key: string; a: EvalCase | null; b: EvalCase | null; kind: DiffKind }

const keptCount = (c: EvalCase) => (c.memories ?? []).filter((m) => m.status === "active" || m.status === "tentative").length;

export function diffRuns(a: EvalCase[], b: EvalCase[]): CaseDiff[] {
  const right = new Map(b.map((c) => [sourceCaseId(c), c]));
  const left = new Map(a.map((c) => [sourceCaseId(c), c]));
  return Array.from(new Set([...Array.from(left.keys()), ...Array.from(right.keys())])).map((key) => {
    const x = left.get(key) ?? null;
    const y = right.get(key) ?? null;
    return { key, a: x, b: y, kind: diffKind(x, y) };
  });
}

function diffKind(a: EvalCase | null, b: EvalCase | null): DiffKind {
  if (!a || !b || a.grade === "not_evaluated" || b.grade === "not_evaluated") return "insufficient";
  const aOk = a.grade === "passed";
  const bOk = b.grade === "passed";
  if (aOk && bOk) {
    const known = a.memories !== null && b.memories !== null;
    // Two engines always word a memory differently, so wording alone is not a difference; how many they kept is.
    return known && keptCount(a) !== keptCount(b) ? "different_acceptable" : "both_correct";
  }
  if (aOk) return "only_a";
  if (bOk) return "only_b";
  return "both_incorrect";
}

/**
 * Names a leader only on a fair pair, and only when the gap is bigger than luck: an exact sign test on the
 * conversations where just one side was right. 5 to 0 is the smallest gap that counts at the 10% level.
 */
export function verdict(a: EvalRun, b: EvalRun, diffs: CaseDiff[]) {
  const fair = comparable(a, b);
  if (!fair.ok) return { winner: null, text: `No winner: ${fair.reasons.join(" ")}` };
  const onlyA = diffs.filter((d) => d.kind === "only_a").length;
  const onlyB = diffs.filter((d) => d.kind === "only_b").length;
  const n = onlyA + onlyB;
  const p = signTest(Math.max(onlyA, onlyB), n);
  const tally = `Only ${a.name} was right on ${onlyA}, only ${b.name} on ${onlyB}.`;
  if (n === 0 || p >= 0.1) return { winner: null, text: `Too close to call. ${tally}` };
  const demo = a.provenance === "synthetic_demo" ? " These are made-up demo results, not a measurement." : "";
  return { winner: onlyA > onlyB ? a.id : b.id, text: `${onlyA > onlyB ? a.name : b.name} did better on these questions. ${tally}${demo}` };
}

/** Two-sided chance of a split at least this lopsided if both sides were equal. */
export function signTest(k: number, n: number): number {
  if (n === 0) return 1;
  let tail = 0;
  let choose = 1;
  for (let i = 0; i <= n; i++) {
    if (i >= k) tail += choose;
    choose = (choose * (n - i)) / (i + 1);
  }
  return Math.min(1, (2 * tail) / 2 ** n);
}
