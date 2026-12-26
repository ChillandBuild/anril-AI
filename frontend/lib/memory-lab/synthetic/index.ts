// Made-up data that shows what a fully recorded run looks like. Everything is marked synthetic_demo.
// Nothing here is a measurement of any engine or model.
import type { Budget, EvalCase, EvalRun, Incident, SpendOperation, TenantScope } from "../contract";
import { ASTROTAMIL } from "./astrotamil";
import { buildCase, type DemoRun } from "./build";
import { CLINIC } from "./clinic";
import { incidentsFor } from "./incidents";
import { KELIR } from "./kelir";
import type { ScenarioSet, Variant } from "./scenario";
import { operation } from "./spend";
import { TENANTS } from "./tenants";

const WRITER = "openai/gpt-6-luna";
const WRITER_B = "deepseek/deepseek-v4.1-flash-1214";
const REPLY = "google/gemini-3.8-flash";
const REPLY_B = "google/gemini-3.1-flash-lite";

const VARIANTS: { variant: Variant; name: string; description: string; engine: DemoRun["engine"]; writer: string; reply: string; day: string; sequence: number | null }[] = [
  { variant: "ninai", name: "Demo A: Ninai", description: "Ninai with one writer.", engine: "ninai", writer: WRITER, reply: REPLY, day: "2026-12-18", sequence: 2 },
  { variant: "mem0", name: "Demo B: Mem0 Native", description: "Mem0's own path, same questions.", engine: "mem0_oss", writer: WRITER, reply: REPLY, day: "2026-12-18", sequence: null },
  { variant: "writer_b", name: "Demo C: other writer", description: "Like demo A, only the writer changes.", engine: "ninai", writer: WRITER_B, reply: REPLY, day: "2026-12-19", sequence: null },
  { variant: "reply_b", name: "Demo D: other reply model", description: "Like demo A, only the reply model changes.", engine: "ninai", writer: WRITER, reply: REPLY_B, day: "2026-12-19", sequence: null },
  { variant: "earlier", name: "Demo E: earlier Ninai", description: "An older setting of demo A.", engine: "ninai", writer: WRITER, reply: REPLY, day: "2026-12-10", sequence: 1 },
];

const runs: EvalRun[] = [];
const cases: EvalCase[] = [];
const operations: SpendOperation[] = [];
const budgets: Budget[] = [];

function runOf(scope: TenantScope, id: string, v: (typeof VARIANTS)[number]): EvalRun {
  return {
    id, name: v.name, description: v.description, dataset: "Demo conversations", datasetFingerprint: `demo-${scope.tenantId}-1`,
    scoring: "demo-key-1", format: "demo@1", provenance: "synthetic_demo", engine: v.engine, writerModel: v.writer, replyModel: v.reply,
    configuration: { writerMode: v.engine === "mem0_oss" ? "native" : "single", extractionTiming: "immediate", embedding: "gemini-embedding-2" },
    sequence: v.sequence, startedAt: `${v.day}T10:00:00Z`, status: "completed", statusReason: null,
    source: { path: "frontend/lib/memory-lab/synthetic", sha256: null, kind: "synthetic_fixture" }, tenantIds: [scope.tenantId],
  };
}

function addSet({ scope, scenarios }: ScenarioSet) {
  for (const v of VARIANTS) {
    const id = `demo-${scope.tenantId}-${v.variant}`;
    runs.push(runOf(scope, id, v));
    for (const s of scenarios) {
      const built = buildCase(s, { ...v, id }, scope);
      cases.push(built.case);
      operations.push(...built.operations);
    }
  }
  budgets.push({ key: `demo-${scope.tenantId}`, tenantId: scope.tenantId, capUsd: 0.5, haltOnUnresolved: true, halted: false, haltReason: null, provenance: "synthetic_demo" });
}
[KELIR, ASTROTAMIL, CLINIC].forEach(addSet);

// Demo F: one writer call got no answer, so nobody knows if it was billed. The run stops there.
const BLOCKED = "demo-kelir-blocked";
const blockedAt = "2026-12-20T10:00:00Z";
const reason = "One call has no confirmed bill, so spending stopped until a person decides.";
runs.push({
  ...runOf(KELIR.scope, BLOCKED, { ...VARIANTS[0], name: "Demo F: blocked by a bill", description: "Stopped after an unconfirmed charge.", day: "2026-12-20", sequence: null }),
  status: "blocked", statusReason: reason,
});
const first = buildCase(KELIR.scenarios[1], { ...VARIANTS[0], id: BLOCKED, day: "2026-12-20" }, KELIR.scope);
cases.push(first.case);
operations.push(...first.operations);
const blockedOp = { runId: BLOCKED, scope: KELIR.scope, engine: "ninai" as const, modelId: WRITER, at: blockedAt };
operations.push(
  operation({ ...blockedOp, caseId: `${BLOCKED}:food-storage`, kind: "writer", purpose: "m1-writer",
    over: { state: "unresolved", actualUsd: null, errorCode: "connection_lost", httpStatus: null, tokens: { input: null, output: null, cached: null }, latencyMs: null } }),
  operation({ ...blockedOp, caseId: `${BLOCKED}:call-me-name`, kind: "writer", purpose: "m1-writer",
    over: { state: "reserved", actualUsd: null, httpStatus: null, tokens: { input: null, output: null, cached: null }, latencyMs: null } }),
);
budgets.push({ key: BLOCKED, tenantId: "kelir", capUsd: 0.05, haltOnUnresolved: true, halted: true, haltReason: reason, provenance: "synthetic_demo" });

const incidents: Incident[] = incidentsFor(runs, cases, operations);

export const SYNTHETIC = { tenants: TENANTS, runs, cases, operations, budgets, incidents };
