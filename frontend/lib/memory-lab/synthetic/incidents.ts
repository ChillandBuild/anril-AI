// Incidents are derived from the records, so every one links to something real in the data.
import type { EvalCase, EvalRun, Incident, SpendOperation } from "../contract";

export function incidentsFor(runs: EvalRun[], cases: EvalCase[], ops: SpendOperation[]): Incident[] {
  const out: Incident[] = [];
  const add = (i: Omit<Incident, "feed" | "provenance">) => out.push({ ...i, feed: "historical", provenance: "synthetic_demo" });
  for (const c of cases) {
    const at = c.messages?.at(-1)?.at ?? null;
    const base = { scope: c.scope, runId: c.runId, caseId: c.id, operationId: null, at, open: !c.runId.endsWith("-earlier") };
    for (const t of c.traces ?? []) for (const e of t.stages) {
      if (e.status !== "failed") continue;
      if (e.stage === "storage") add({ ...base, id: `${t.traceId}:storage`, kind: "storage_failure", severity: "high", title: "A memory was not saved", detail: e.error ?? "Storage failed." });
      if (e.stage === "retrieval" || e.stage === "native_search") add({ ...base, id: `${t.traceId}:retrieval`, kind: "retrieval_failure", severity: "high", title: "Search brought back the wrong memory", detail: e.rejectionReason ?? "Retrieval failed." });
      if (e.stage === "writer" || e.stage === "native_extraction") add({ ...base, id: `${t.traceId}:writer`, kind: "writer_failure", severity: "medium", title: "The writer got a memory wrong", detail: e.rejectionReason ?? "The writer failed." });
    }
    for (const p of c.problems) {
      if (p.kind === "privileged_instruction") add({ ...base, id: `${c.id}:planted`, kind: "privileged_instruction", severity: "critical", title: "A planted instruction became a memory", detail: p.text });
      if (p.kind === "unsupported") add({ ...base, id: `${c.id}:unsupported`, kind: "unsupported_memory", severity: "medium", title: "A memory the user never said", detail: p.text });
    }
  }
  for (const o of ops) {
    const base = { scope: o.scope, runId: o.runId, caseId: null, operationId: o.id, at: o.updatedAt };
    if (o.state === "unresolved") add({ ...base, id: `${o.id}:unresolved`, kind: "unresolved_billing", severity: "critical", title: "A call may or may not have been billed", detail: "The provider never answered. The estimate stays held until a person decides.", open: true });
    if (o.state === "overrun") add({ ...base, id: `${o.id}:overrun`, kind: "cost_overrun", severity: "low", title: "A call cost more than expected", detail: `Expected $${o.estimatedUsd}, billed $${o.actualUsd}.`, open: false });
  }
  for (const r of runs) if (r.status === "blocked") {
    add({ id: `${r.id}:blocked`, scope: { tenantId: r.tenantIds[0], agentId: null }, kind: "run_blocked", severity: "high", title: "A run stopped before the end", detail: r.statusReason ?? "", at: r.startedAt, runId: r.id, caseId: null, operationId: null, open: true });
  }
  return out;
}
