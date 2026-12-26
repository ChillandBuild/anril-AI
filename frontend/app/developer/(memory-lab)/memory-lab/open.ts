// SERVER ONLY. The one way a Memory Lab page gets data: the access check first, then one tenant's slice.
import { notFound } from "next/navigation";
import type { EvalRun, LabData, Metric } from "@/lib/memory-lab/contract";
import { requireMemoryLab } from "@/lib/memory-lab/gate";
import { DEFAULT_TENANT, defaultRun, knownTenant, loadLab, tenantRunMetrics, tenantRuns } from "@/lib/memory-lab/load";

export type SearchParams = Record<string, string | string[] | undefined>;

export interface LabPage {
  data: LabData;
  /** The run on screen. null only when this tenant has no run at all. */
  run: EvalRun | null;
  /** The second run on the comparison pages. */
  other: EvalRun | null;
  metrics: Record<string, Metric[]>;
  /** True when the address named a run this tenant does not have. */
  runMissing: boolean;
  params: Record<string, string>;
}

const one = (v: string | string[] | undefined) => (typeof v === "string" && v.length <= 200 ? v : undefined);

/** null = the backend could not confirm the login. */
export async function openLab(search: SearchParams, opts: { compare?: boolean; allRuns?: boolean } = {}): Promise<LabPage | null> {
  if (!(await requireMemoryLab())) return null;
  const tenantId = one(search.tenant) ?? DEFAULT_TENANT;
  if (!knownTenant(tenantId)) notFound();

  const runs = tenantRuns(tenantId);
  const asked = one(search.run);
  const run = runs.find((r) => r.id === asked) ?? defaultRun(tenantId);
  const other = opts.compare ? runs.find((r) => r.id === one(search.other)) ?? null : null;
  const ids = opts.allRuns ? runs.map((r) => r.id) : [run?.id, other?.id].filter((x): x is string => Boolean(x));

  const params: Record<string, string> = {};
  for (const k of Object.keys(search)) { const v = one(search[k]); if (v !== undefined) params[k] = v; }
  return {
    data: loadLab(tenantId, ids), run, other, metrics: tenantRunMetrics(tenantId),
    runMissing: asked !== undefined && run?.id !== asked, params,
  };
}
