// Numbers for the Cost & Performance page. Pure and read-only.
import { percentile, spendTotals, uniqueOperations, type SimulatorInput } from "./cost";
import type { Budget, ReservationState, SpendOperation } from "./contract";

export const STATE_LABEL: Record<ReservationState, string> = {
  reserved: "Reserved", settled: "Billed", released_unbilled: "Released, not billed", unresolved: "Unresolved", overrun: "Billed over estimate",
};

export const STATE_HELP: Record<ReservationState, string> = {
  reserved: "Money is set aside for a call that has not finished.",
  settled: "The provider confirmed the bill.",
  released_unbilled: "The call was not billed, so the money set aside was given back.",
  unresolved: "The provider may or may not have billed. The estimate stays held until a person decides.",
  overrun: "Billed, and the bill was higher than the estimate.",
};

export const KINDS: SpendOperation["kind"][] = ["writer", "reply", "embedding"];
export const STATES = Object.keys(STATE_LABEL) as ReservationState[];

export function costView(input: SpendOperation[]) {
  const ops = uniqueOperations(input);
  return {
    ops,
    totals: spendTotals(ops),
    noEstimate: ops.filter((o) => o.state !== "released_unbilled" && o.estimatedUsd === null).length,
    noTokens: ops.filter((o) => o.tokens.input === null && o.tokens.output === null).length,
    latency: KINDS.map((kind) => {
      const values = ops.filter((o) => o.kind === kind).map((o) => o.latencyMs);
      return {
        kind,
        calls: values.length,
        recorded: values.filter((v) => v !== null).length,
        p50: percentile(values, 50),
        p95: percentile(values, 95),
      };
    }),
  };
}

export interface UnitCost {
  label: string;
  divisor: number | null;
  usd: number | null;
  reason: string | null;
}

/** Confirmed money only. A divisor that is 0 or unknown gives no number. */
export function unitCost(label: string, confirmedUsd: number | null, divisor: number | null): UnitCost {
  const reason =
    confirmedUsd === null ? "No call in this run has a confirmed bill."
    : divisor === null ? "The count to divide by was not recorded."
    : divisor === 0 ? "The count to divide by is 0."
    : null;
  return { label, divisor, reason, usd: reason ? null : confirmedUsd! / divisor! };
}

export interface BudgetUse {
  budget: Budget;
  /** The run this budget is for, or null when it covers the whole client. */
  runId: string | null;
  usedUsd: number;
  remainingUsd: number;
  calls: number;
  runs: number;
  unpriced: number;
}

/**
 * A call counts against one budget only: its run's own budget when there is one, else the client's.
 * Calls of another provenance are never added in.
 */
export function budgetUse(budgets: Budget[], ops: SpendOperation[], runIds: string[]): BudgetUse[] {
  const ownRuns = budgets.filter((b) => runIds.includes(b.key)).map((b) => b.key);
  return budgets.map((budget) => {
    const runId = runIds.includes(budget.key) ? budget.key : null;
    const mine = uniqueOperations(ops).filter((o) =>
      o.scope.tenantId === budget.tenantId && o.provenance === budget.provenance &&
      (runId ? o.runId === runId : o.runId === null || !ownRuns.includes(o.runId)));
    const t = spendTotals(mine);
    return {
      budget, runId, usedUsd: t.committedUsd, remainingUsd: budget.capUsd - t.committedUsd, calls: mine.length,
      runs: new Set(mine.map((o) => o.runId)).size, unpriced: t.unpriced.length,
    };
  });
}

export const fmtUsd = (v: number) => `$${v.toFixed(v !== 0 && Math.abs(v) < 1 ? 5 : 2)}`;
export const fmtInr = (v: number) => `₹${v.toFixed(v !== 0 && Math.abs(v) < 1 ? 4 : 2)}`;

/** Always UTC and built from the text itself, so server and browser print the same thing. */
export function fmtTime(iso: string | null): string | null {
  return iso === null ? null : iso.replace("T", " ").replace(/(\.\d+)?(Z|\+00:00)$/, " UTC");
}

// ---------------------------------------------------------------- simulator

export const SIM_FIELDS = [
  ["dailyUsers", "Daily users"],
  ["messagesPerUser", "Messages per user per day"],
  ["extractionPercent", "Share sent to the writer (%)"],
  ["batchSize", "Messages per writer call (batch size)"],
  ["writerInputTokens", "Writer tokens in, per call"],
  ["writerOutputTokens", "Writer tokens out, per call"],
  ["replyInputTokens", "Reply tokens in, per call"],
  ["replyOutputTokens", "Reply tokens out, per call"],
  ["embeddingsPerMessage", "Embeddings per message"],
  ["embeddingTokens", "Tokens per embedding"],
] as const;

export const SIM_PRICES = [
  ["writerInUsd", "Writer input, $ per 1M tokens"],
  ["writerOutUsd", "Writer output, $ per 1M tokens"],
  ["replyInUsd", "Reply input, $ per 1M tokens"],
  ["replyOutUsd", "Reply output, $ per 1M tokens"],
  ["embeddingInUsd", "Embedding, $ per 1M tokens"],
  ["usdToInr", "Rupees per US dollar"],
] as const;

export type SimKey = (typeof SIM_FIELDS)[number][0] | (typeof SIM_PRICES)[number][0];
export type SimForm = Record<SimKey, string>;

export function parseSim(form: SimForm): { ok: true; input: SimulatorInput } | { ok: false; errors: string[] } {
  const errors: string[] = [];
  const n = {} as Record<SimKey, number>;
  if (SIM_PRICES.some(([key]) => !form[key].trim())) errors.push("Enter a price first.");
  for (const [key, label] of [...SIM_FIELDS, ...SIM_PRICES]) {
    const text = form[key].trim();
    const v = Number(text);
    n[key] = v;
    const isPrice = SIM_PRICES.some(([k]) => k === key);
    if (!text) errors.push(isPrice ? `Missing: ${label}.` : `Enter a number for: ${label}.`);
    else if (!Number.isFinite(v) || v < 0) errors.push(`${label} must be a number, 0 or more.`);
    else if (key === "extractionPercent" && v > 100) errors.push("The share sent to the writer must be 0 to 100 %.");
    else if (key === "batchSize" && (!Number.isInteger(v) || v < 1)) errors.push("Batch size must be a whole number, 1 or more.");
  }
  if (errors.length) return { ok: false, errors };
  const { extractionPercent, ...rest } = n;
  return { ok: true, input: { ...rest, extractionShare: extractionPercent / 100 } };
}
