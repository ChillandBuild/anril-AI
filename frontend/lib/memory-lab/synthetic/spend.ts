// Demo spending. Amounts are invented for the demo; they are not any provider's prices.
import type { Engine, SpendOperation, TenantScope } from "../contract";

export const DEMO_USD_TO_INR = 90;
const TYPICAL = {
  writer: { estimate: 0.0003, actual: 0.00021, input: 900, output: 120, ms: 1400 },
  reply: { estimate: 0.0006, actual: 0.00044, input: 1600, output: 90, ms: 1900 },
  embedding: { estimate: 0.00002, actual: 0.000012, input: 24, output: 0, ms: 160 },
} as const;

/** A small repeatable number from a name, so every build gives the same data. */
export function wobble(name: string, range: number): number {
  let h = 2166136261;
  for (let i = 0; i < name.length; i++) h = Math.imul(h ^ name.charCodeAt(i), 16777619) >>> 0;
  return h % range;
}

export interface OpInput {
  runId: string;
  caseId: string;
  scope: TenantScope;
  engine: Engine;
  kind: SpendOperation["kind"];
  modelId: string;
  /** What the call was for, e.g. "m1-writer". */
  purpose: string;
  at: string;
  over?: Partial<SpendOperation>;
}

export function operation(i: OpInput): SpendOperation {
  const t = TYPICAL[i.kind];
  const operationId = `${i.caseId}:${i.purpose}`;
  const extra = wobble(operationId, 200);
  return {
    id: `${operationId}:a1`, operationId, scope: i.scope, runId: i.runId, caseId: i.caseId, engine: i.engine, kind: i.kind, isRetry: false,
    modelId: i.modelId, provider: i.modelId.startsWith("gemini-embedding") ? "google" : "openrouter", state: "settled",
    estimatedUsd: t.estimate, actualUsd: t.actual,
    tokens: { input: t.input + (i.kind === "embedding" ? 0 : extra), output: t.output, cached: i.kind === "embedding" ? null : extra },
    latencyMs: t.ms + extra * 3, errorCode: null, httpStatus: 200, createdAt: i.at, updatedAt: i.at, provenance: "synthetic_demo", ...i.over,
  };
}

export const chargeInr = (op: SpendOperation) => (op.actualUsd === null ? null : op.actualUsd * DEMO_USD_TO_INR);
