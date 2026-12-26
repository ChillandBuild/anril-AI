"use client";
import type { CompanionRequestLog, CompanionRequestRow } from "@/lib/api";
import { formatMs } from "@/components/agents/playground";
import { CARD } from "@/components/agents/ui";

const STAGES = {
  agent_lookup: "Agent lookup", slot_wait: "Wait for capacity", setup: "Setup", memory_retrieval: "Memory retrieval",
  knowledge_retrieval: "Knowledge retrieval", prompt_build: "Build prompt", reply_generation: "Generate reply",
  reply_finalize: "Finish reply", save_exchange: "Save exchange", memory_write: "Memory write",
} as const;

type Stage = keyof typeof STAGES;
export function summarizeRecentRequests(rows: CompanionRequestRow[]) {
  const groups = new Map<string, { name: string; rows: CompanionRequestRow[] }>();
  for (const row of rows) {
    const key = row.companion_id ?? "unknown";
    const group = groups.get(key) ?? { name: row.companion_name ?? "Unknown character", rows: [] };
    group.rows.push(row);
    groups.set(key, group);
  }
  return Array.from(groups.entries()).map(([id, group]) => {
    const measured = group.rows.filter((row) => row.diagnostics != null);
    const stages = (Object.keys(STAGES) as Stage[]).flatMap((key) => {
      const values = measured.flatMap((row) => {
        const value = row.diagnostics?.stages_ms[key];
        return typeof value === "number" && Number.isFinite(value) ? [value] : [];
      });
      return values.length ? [{ key, mean: values.reduce((a, b) => a + b, 0) / values.length, count: values.length }] : [];
    });
    const usages = measured.flatMap((row) => row.diagnostics?.usage ? [row.diagnostics.usage] : []);
    const token = (key: "input_tokens" | "output_tokens" | "embedding_tokens") => {
      const values = usages.flatMap((usage) => typeof usage[key] === "number" ? [usage[key]] : []);
      return values.length ? { total: values.reduce((a, b) => a + b, 0), count: values.length } : null;
    };
    return { id, ...group, measured: measured.length, errors: group.rows.filter((r) => r.status >= 400 || r.diagnostics?.outcome === "error").length, stages, usages, input: token("input_tokens"), output: token("output_tokens"), embedding: token("embedding_tokens") };
  });
}

export function UsageDiagnostics({ log }: { log: CompanionRequestLog | null }) {
  const groups = summarizeRecentRequests(log?.requests ?? []);
  return <section className={CARD} aria-labelledby="recent-diagnostics">
    <h3 id="recent-diagnostics" className="text-sm font-semibold text-ink">Recent request diagnostics</h3>
    <p className="mt-1 text-xs text-ink-secondary">Connected API only. Based on {log ? `${log.requests.length} recent requests returned` : "the recent requests returned"} from the last 30 days, not all requests in that period. Older requests may not have diagnostics. Stage averages include only requests that measured that stage; token totals include only reported usage and can be incomplete.</p>
    {!log ? <p className="mt-3 text-sm text-ink-secondary">Recent request data is unavailable.</p> : groups.length === 0 ? <p className="mt-3 text-sm text-ink-secondary">No recent requests.</p> : <div className="mt-3 grid gap-3 lg:grid-cols-2">{groups.map((group) => <article key={group.id} className="min-w-0 rounded-xl border border-border-subtle p-3 text-sm">
      <h4 className="font-semibold text-ink">{group.name}</h4>
      <p className="mt-1 text-xs text-ink-secondary">{group.rows.length} requests · {group.errors} errors · diagnostics on {group.measured}</p>
      <h5 className="mt-3 text-xs font-semibold text-ink">Average stage time</h5>
      {group.stages.length ? <dl className="mt-1 space-y-1 text-xs">{group.stages.map((stage) => <div key={stage.key} className="flex justify-between gap-3"><dt>{STAGES[stage.key]}</dt><dd className="text-right tabular-nums">{formatMs(stage.mean)} <span className="text-ink-muted">({stage.count} measured)</span></dd></div>)}</dl> : <p className="mt-1 text-xs text-ink-muted">No stage timings available.</p>}
      <h5 className="mt-3 text-xs font-semibold text-ink">Reported tokens</h5>
      {group.usages.length ? <><p className="mt-1 text-xs text-ink-secondary">Usage reported for {group.usages.reduce((n, u) => n + u.calls_with_usage, 0)} of {group.usages.reduce((n, u) => n + u.calls, 0)} model calls in {group.usages.length} requests with usage details.</p><dl className="mt-1 space-y-1 text-xs">{([["Input", group.input], ["Output", group.output], ["Embedding", group.embedding]] as const).map(([label, value]) => <div key={label} className="flex justify-between gap-3"><dt>{label}</dt><dd>{value ? `${value.total.toLocaleString("en-IN")} (${value.count} requests reported)` : "Not available"}</dd></div>)}</dl></> : <p className="mt-1 text-xs text-ink-muted">No token measurements available.</p>}
    </article>)}</div>}
  </section>;
}
