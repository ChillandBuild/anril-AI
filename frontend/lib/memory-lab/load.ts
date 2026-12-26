// SERVER ONLY (reads files). Builds one tenant's slice. A page asks for a tenant and the runs on screen; it never
// receives another tenant's cases, spending or incidents.
import { loadHistorical } from "./adapters/historical";
import { attributeFailure } from "./attribution";
import { CONTRACT_VERSION, type EvalCase, type EvalRun, type LabData } from "./contract";
import { runMetrics } from "./metrics";
import { REGISTRY } from "./registry";
import { SYNTHETIC } from "./synthetic";

export const DEFAULT_TENANT = "kelir";

let cache: { runs: EvalRun[]; cases: EvalCase[]; notes: string[] } | null = null;

function everything() {
  if (cache) return cache;
  const h = loadHistorical();
  const cases = [...h.cases, ...SYNTHETIC.cases].map((c) => (c.attribution ? c : { ...c, attribution: attributeFailure(c) }));
  cache = { runs: [...h.runs, ...SYNTHETIC.runs], cases, notes: h.notes };
  return cache;
}

export const knownTenant = (id: string) => SYNTHETIC.tenants.some((t) => t.id === id);

/** Newest first, made-up demo runs last. */
export function tenantRuns(tenantId: string): EvalRun[] {
  const mine = everything().runs.filter((r) => r.tenantIds.includes(tenantId));
  const real = mine.filter((r) => r.provenance !== "synthetic_demo");
  const files = Array.from(new Set(real.map((r) => r.source.path))).reverse();
  const demo = mine.filter((r) => r.provenance === "synthetic_demo").sort((x, y) => Number(x.format !== "demo@1") - Number(y.format !== "demo@1"));
  return [...files.flatMap((f) => real.filter((r) => r.source.path === f)), ...demo];
}

/** What opens first: the newest finished run whose conversations can be read. */
export function defaultRun(tenantId: string): EvalRun | null {
  const readable = new Set(everything().cases.filter((c) => c.scope.tenantId === tenantId && c.messages !== null).map((c) => c.runId));
  const runs = tenantRuns(tenantId);
  const challenge = runs.filter((r) => r.format === "challenge-result@1");
  return challenge.find((r) => readable.has(r.id)) ?? runs.find((r) => readable.has(r.id)) ?? runs[0] ?? null;
}

/** Unknown run ids (or another tenant's) are dropped, never loaded. */
export function loadLab(tenantId: string, runIds: string[]): LabData {
  const tenant = SYNTHETIC.tenants.find((t) => t.id === tenantId);
  if (!tenant) throw new Error("Unknown tenant");
  const runs = tenantRuns(tenantId);
  const allowed = new Set(runs.filter((r) => runIds.includes(r.id)).map((r) => r.id));
  const mine = <T extends { scope: { tenantId: string } }>(rows: T[]) => rows.filter((x) => x.scope.tenantId === tenantId);
  return {
    contractVersion: CONTRACT_VERSION,
    tenant,
    tenants: SYNTHETIC.tenants.map(({ id, name, isClient }) => ({ id, name, isClient })),
    runs,
    cases: mine(everything().cases).filter((c) => allowed.has(c.runId)),
    operations: mine(SYNTHETIC.operations),
    budgets: SYNTHETIC.budgets.filter((b) => b.tenantId === tenantId),
    incidents: mine(SYNTHETIC.incidents),
    registry: REGISTRY,
    notices: everything().notes,
  };
}

/** Headline numbers of every run of one tenant, for trends and pickers. Numbers only, no conversations. */
export function tenantRunMetrics(tenantId: string) {
  const cases = everything().cases.filter((c) => c.scope.tenantId === tenantId);
  const ops = SYNTHETIC.operations.filter((o) => o.scope.tenantId === tenantId);
  return Object.fromEntries(tenantRuns(tenantId).map((r) => [r.id, runMetrics(r, cases, ops)]));
}
