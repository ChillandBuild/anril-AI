"use client";
import { useEffect, useState } from "react";
import { cn } from "@/lib/utils";
import { agentConfigApi, type ModelComparisonResponse } from "@/lib/agentConfigApi";
import { CARD, LoadingRows } from "@/components/agents/ui";

function formatUsd(val: number): string {
  return `$${val < 0.1 ? val.toFixed(4) : val.toFixed(2)}`;
}

/**
 * Honest model comparison showing server-catalogue reference pricing and real measured
 * accuracy / latency ONLY where recorded. Never fabricates metrics; never renders
 * verified/unverified model badges or restrictions.
 */
export function ModelComparisonTable({
  selectedReplyId,
  selectedWriterId,
}: {
  selectedReplyId?: string | null;
  selectedWriterId?: string | null;
}) {
  const [data, setData] = useState<ModelComparisonResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [roleFilter, setRoleFilter] = useState<"all" | "reply" | "writer">("all");

  useEffect(() => {
    let alive = true;
    agentConfigApi
      .modelComparison()
      .then((res) => {
        if (alive) setData(res);
      })
      .catch((err: Error) => {
        if (alive) setError(err.message || "Could not load model comparison.");
      });
    return () => {
      alive = false;
    };
  }, []);

  if (error) {
    return (
      <section className={CARD} aria-labelledby="model-comparison-heading">
        <h4 id="model-comparison-heading" className="text-sm font-semibold text-ink">
          Model comparison
        </h4>
        <p className="mt-1 text-xs text-ink-secondary">{error}</p>
      </section>
    );
  }
  if (!data) {
    return (
      <section className={CARD} aria-labelledby="model-comparison-heading">
        <h4 id="model-comparison-heading" className="mb-2 text-sm font-semibold text-ink">
          Model comparison
        </h4>
        <LoadingRows rows={2} />
      </section>
    );
  }

  const rows = data.models.filter((m) =>
    roleFilter === "all" ? true : roleFilter === "reply" ? m.can_reply : m.can_write,
  );

  return (
    <section className={cn(CARD, "space-y-3")} aria-labelledby="model-comparison-heading">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h4 id="model-comparison-heading" className="text-sm font-semibold text-ink">
            Model comparison
          </h4>
          <p className="mt-0.5 text-xs text-ink-secondary">{data.accuracy_note}</p>
        </div>
        <div className="flex gap-1 rounded-xl bg-surface-mid p-1" role="group" aria-label="Filter models by role">
          {(["all", "reply", "writer"] as const).map((role) => (
            <button
              key={role}
              type="button"
              aria-pressed={roleFilter === role}
              onClick={() => setRoleFilter(role)}
              className={cn(
                "rounded-lg px-2.5 py-1 text-xs font-medium capitalize",
                roleFilter === role ? "bg-white text-ink shadow-sm" : "text-ink-secondary hover:text-ink",
              )}
            >
              {role === "all" ? "All" : role === "reply" ? "Reply" : "Writer"}
            </button>
          ))}
        </div>
      </div>

      {rows.length === 0 ? (
        <p className="text-xs text-ink-secondary">No models are enabled for this workspace yet.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[640px] text-left text-xs">
            <thead className="border-b border-border-subtle text-ink-muted">
              <tr>
                <th className="py-2 pr-3 font-medium">Model</th>
                <th className="py-2 pr-3 font-medium">Roles</th>
                <th className="py-2 pr-3 font-medium">Ref. pricing (USD / 1M)</th>
                <th className="py-2 pr-3 font-medium">Measured latency</th>
                <th className="py-2 pr-3 font-medium">Measured accuracy</th>
                <th className="py-2 font-medium">Samples</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-subtle">
              {rows.map((m) => {
                const isSelectedReply = selectedReplyId === m.model_id;
                const isSelectedWriter = selectedWriterId === m.model_id;
                return (
                  <tr
                    key={m.model_id}
                    className={cn((isSelectedReply || isSelectedWriter) && "bg-primary/5")}
                  >
                    <td className="py-2.5 pr-3">
                      <div className="font-medium text-ink">{m.display_name}</div>
                      <div className="font-mono text-[11px] text-ink-muted">{m.provider}</div>
                      {(isSelectedReply || isSelectedWriter) && (
                        <div className="mt-1 flex flex-wrap gap-1">
                          {isSelectedReply && (
                            <span className="rounded bg-primary/10 px-1.5 py-0.5 text-[10px] font-semibold text-primary">
                              Reply
                            </span>
                          )}
                          {isSelectedWriter && (
                            <span className="rounded bg-primary/10 px-1.5 py-0.5 text-[10px] font-semibold text-primary">
                              Writer
                            </span>
                          )}
                        </div>
                      )}
                    </td>
                    <td className="py-2.5 pr-3 text-ink-secondary">
                      {[m.can_reply && "Reply", m.can_write && "Writer"].filter(Boolean).join(" · ") || "—"}
                    </td>
                    <td className="py-2.5 pr-3 tabular-nums text-ink-secondary">
                      {m.pricing ? (
                        <div>
                          <div>
                            {formatUsd(m.pricing.input_usd_per_1m)} in · {formatUsd(m.pricing.output_usd_per_1m)} out
                          </div>
                          {m.pricing.source === "catalogue_estimate" && (
                            <div className="text-[10px] text-ink-muted">Reference estimate</div>
                          )}
                        </div>
                      ) : (
                        <span className="text-ink-muted">Unavailable</span>
                      )}
                    </td>
                    <td className="py-2.5 pr-3 tabular-nums text-ink-secondary">
                      {m.measured_median_latency_ms != null ? (
                        `${Math.round(m.measured_median_latency_ms)} ms`
                      ) : (
                        <span className="text-ink-muted">Not measured</span>
                      )}
                    </td>
                    <td className="py-2.5 pr-3 tabular-nums text-ink-secondary">
                      {m.measured_accuracy != null ? (
                        `${Math.round(m.measured_accuracy * 100)}%`
                      ) : (
                        <span className="text-ink-muted">Not measured</span>
                      )}
                    </td>
                    <td className="py-2.5 tabular-nums text-ink-muted">
                      {m.sample_count > 0 ? m.sample_count.toLocaleString("en-IN") : "—"}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      <p className="text-[11px] text-ink-muted">{data.pricing_note}</p>
    </section>
  );
}
