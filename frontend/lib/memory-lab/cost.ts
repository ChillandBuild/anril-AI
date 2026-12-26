// Spending maths. Read-only: nothing here can settle, release or approve anything.
import type { ExchangeRate, SpendOperation } from "./contract";

/** Each reservation has one state, so it lands in exactly one bucket and is never counted twice. */
export interface SpendTotals {
  /** Billed for certain (settled + overrun). */
  confirmedUsd: number;
  /** Set aside for calls still running. */
  reservedUsd: number;
  /** The provider may or may not have billed. Held at the estimate until a person decides. */
  unresolvedUsd: number;
  /** What the budget must treat as gone: the three above. */
  committedUsd: number;
  /** What every counted call was expected to cost. */
  estimatedUsd: number;
  counts: Record<SpendOperation["state"], number>;
  calls: { writer: number; reply: number; embedding: number; retry: number };
  tokens: { input: number; output: number; cached: number };
  /** Operations whose price was never recorded. Totals leave them out, and the screen must say so. */
  unpriced: string[];
}

/** Same reservation id twice (for example in two exports) counts once; the latest update wins. */
export function uniqueOperations(ops: SpendOperation[]): SpendOperation[] {
  const byId = new Map<string, SpendOperation>();
  for (const op of ops) {
    const seen = byId.get(op.id);
    if (!seen || (op.updatedAt ?? "") > (seen.updatedAt ?? "")) byId.set(op.id, op);
  }
  return Array.from(byId.values());
}

/** The amount this operation counts for. Released = 0. null = unknown price. */
export function chargeUsd(op: SpendOperation): number | null {
  if (op.state === "released_unbilled") return 0;
  if (op.state === "settled" || op.state === "overrun") return op.actualUsd;
  return op.estimatedUsd;
}

export function spendTotals(input: SpendOperation[]): SpendTotals {
  const ops = uniqueOperations(input);
  const t: SpendTotals = {
    confirmedUsd: 0, reservedUsd: 0, unresolvedUsd: 0, committedUsd: 0, estimatedUsd: 0,
    counts: { reserved: 0, settled: 0, released_unbilled: 0, unresolved: 0, overrun: 0 },
    calls: { writer: 0, reply: 0, embedding: 0, retry: 0 },
    tokens: { input: 0, output: 0, cached: 0 },
    unpriced: [],
  };
  for (const op of ops) {
    t.counts[op.state] += 1;
    t.calls[op.kind] += 1;
    if (op.isRetry) t.calls.retry += 1;
    t.tokens.input += op.tokens.input ?? 0;
    t.tokens.output += op.tokens.output ?? 0;
    t.tokens.cached += op.tokens.cached ?? 0;
    if (op.state !== "released_unbilled") t.estimatedUsd += op.estimatedUsd ?? 0;
    const usd = chargeUsd(op);
    if (usd === null) { t.unpriced.push(op.id); continue; }
    if (op.state === "settled" || op.state === "overrun") t.confirmedUsd += usd;
    else if (op.state === "reserved") t.reservedUsd += usd;
    else if (op.state === "unresolved") t.unresolvedUsd += usd;
  }
  t.committedUsd = t.confirmedUsd + t.reservedUsd + t.unresolvedUsd;
  return t;
}

/** Nearest-rank percentile of recorded values only. null when nothing was recorded. */
export function percentile(values: (number | null)[], p: number): number | null {
  const known = values.filter((v): v is number => v !== null).sort((a, b) => a - b);
  if (known.length === 0) return null;
  return known[Math.max(0, Math.ceil((p / 100) * known.length) - 1)];
}

export const toInr = (usd: number, rate: ExchangeRate) => usd * rate.usdToInr;

export interface SimulatorInput {
  dailyUsers: number;
  messagesPerUser: number;
  /** Share of messages that reach the writer, 0 to 1. */
  extractionShare: number;
  batchSize: number;
  writerInputTokens: number;
  writerOutputTokens: number;
  replyInputTokens: number;
  replyOutputTokens: number;
  embeddingsPerMessage: number;
  embeddingTokens: number;
  writerInUsd: number;
  writerOutUsd: number;
  replyInUsd: number;
  replyOutUsd: number;
  embeddingInUsd: number;
  usdToInr: number;
}

/** 1,000 users × 10 messages, half sent to the writer in batches of 5 = 1,000 writer calls a day. */
export function simulateCost(i: SimulatorInput) {
  const messages = i.dailyUsers * i.messagesPerUser;
  const writerCalls = Math.ceil((messages * i.extractionShare) / Math.max(1, i.batchSize));
  const embeddingCalls = messages * i.embeddingsPerMessage;
  const per1m = (tokens: number, usd: number) => (tokens * usd) / 1_000_000;
  const writer = writerCalls * (per1m(i.writerInputTokens, i.writerInUsd) + per1m(i.writerOutputTokens, i.writerOutUsd));
  const reply = messages * (per1m(i.replyInputTokens, i.replyInUsd) + per1m(i.replyOutputTokens, i.replyOutUsd));
  const embedding = embeddingCalls * per1m(i.embeddingTokens, i.embeddingInUsd);
  const dayUsd = writer + reply + embedding;
  return {
    messages, writerCalls, replyCalls: messages, embeddingCalls,
    writerUsd: writer, replyUsd: reply, embeddingUsd: embedding,
    dayUsd, monthUsd: dayUsd * 30, dayInr: dayUsd * i.usdToInr, monthInr: dayUsd * 30 * i.usdToInr,
    perMessageInr: messages > 0 ? (dayUsd * i.usdToInr) / messages : null,
  };
}
