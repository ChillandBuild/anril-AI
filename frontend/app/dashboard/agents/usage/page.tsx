"use client";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { cn } from "@/lib/utils";
import { companionsApi, type AgentAnalytics, type AgentUsage, type CompanionRequestLog } from "@/lib/api";
import { formatMs } from "@/components/agents/playground";
import { byCharacter, cycleBars, meter, rupees, shortDate } from "@/components/agents/usageView";
import { CARD, ErrorNote, LoadingRows } from "@/components/agents/ui";
import { UsageDiagnostics } from "@/components/agents/UsageDiagnostics";
import { Pagination, usePagedList } from "@/components/ui/Pagination";
import { hasMeasuredDiagnostics, useSettingsScreen } from "@/lib/settingsScreen";

const TONE_BAR = { ok: "bg-primary", near: "bg-warning", over: "bg-danger" } as const;
const TONE_TEXT = { ok: "text-ink-secondary", near: "text-warning", over: "text-danger" } as const;

/**
 * Approved Codex Usage layout.
 * Note: Raw AI provider cost figures (₹ spent per model/operation) are intentionally hidden
 * behind this flag until Prem approves exposing them to business owners.
 */
const SHOW_CLIENT_AI_COSTS = false;

const ANALYTICS_DAY_OPTIONS = [7, 30, 90] as const;

/** This cycle's agent replies against the plan, plus full-window Connected API analytics & latency. */
export default function AgentUsagePage() {
  const settingsScreen = useSettingsScreen();
  const [usage, setUsage] = useState<AgentUsage | null>(null);
  const [calls30d, setCalls30d] = useState<CompanionRequestLog | null>(null);
  const [analytics, setAnalytics] = useState<AgentAnalytics | null>(null);
  const [rangeDays, setRangeDays] = useState<number>(30);
  const [error, setError] = useState("");

  const load = useCallback(() => {
    setError("");
    setUsage(null);
    companionsApi
      .usage()
      .then(setUsage)
      .catch((e: Error) => setError(e.message || "Could not load usage."));
    companionsApi
      .requests({ days: Math.min(30, rangeDays) })
      .then(setCalls30d)
      .catch(() => setCalls30d(null));
    companionsApi
      .analytics({ days: rangeDays })
      .then(setAnalytics)
      .catch(() => setAnalytics(null));
  }, [rangeDays]);
  useEffect(load, [load]);
  const characterPages = usePagedList(usage ? byCharacter(usage) : []);

  if (error) return <div className="p-4 sm:p-6"><ErrorNote message={error} onRetry={load} /></div>;
  if (!usage) return <div className="p-4 sm:p-6"><LoadingRows rows={4} /></div>;

  const m = meter(usage.used, usage.included);
  const bars = cycleBars(usage);
  const max = Math.max(1, ...bars.map((b) => b.count));
  const characters = characterPages.pageItems;
  const cycle = `${shortDate(usage.period_start)}${usage.period_end ? ` – renews ${shortDate(usage.period_end)}` : ""}`;

  return (
    <div className="w-full space-y-4 p-4 sm:p-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-base font-semibold text-ink">Usage &amp; operations</h2>
          <span className="rounded-full bg-primary/10 px-2.5 py-0.5 text-xs font-semibold text-primary">
            {cycle}
          </span>
        </div>
        <div role="radiogroup" aria-label="Analytics range" className="flex gap-1 rounded-xl bg-surface-mid p-1">
          {ANALYTICS_DAY_OPTIONS.map((d) => (
            <button
              key={d}
              type="button"
              role="radio"
              aria-checked={rangeDays === d}
              onClick={() => setRangeDays(d)}
              className={cn(
                "rounded-lg px-2.5 py-1 text-xs font-medium",
                rangeDays === d ? "bg-white text-ink shadow-sm" : "text-ink-secondary hover:text-ink",
              )}
            >
              {d} days
            </button>
          ))}
        </div>
      </div>

      <section className={CARD} aria-labelledby="replies">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h3 id="replies" className="text-sm font-semibold text-ink">Agent replies</h3>
          <span className="text-xs text-ink-muted">Connected API</span>
        </div>
        <div className="mt-2 flex flex-wrap items-baseline gap-2">
          <span className="text-3xl font-semibold tabular-nums text-ink">{usage.used.toLocaleString("en-IN")}</span>
          <span className="text-sm text-ink-secondary">
            {usage.plan ? `of ${usage.included.toLocaleString("en-IN")} included` : "replies this cycle"}
          </span>
          {m && <span className={cn("text-sm font-medium tabular-nums", TONE_TEXT[m.tone])}>{m.pct}%</span>}
        </div>
        {m && (
          <div
            className="mt-3 h-2.5 w-full overflow-hidden rounded-full bg-surface-mid"
            role="meter"
            aria-label="Agent replies used"
            aria-valuemin={0}
            aria-valuemax={usage.included}
            aria-valuenow={usage.used}
          >
            <div className={cn("h-full rounded-full", TONE_BAR[m.tone])} style={{ width: `${m.bar}%` }} />
          </div>
        )}
        {!usage.plan && (
          <p className="mt-3 text-sm text-ink-secondary">
            Agent replies aren&apos;t on your plan yet. Every reply is still counted here. Contact us to add a plan.
          </p>
        )}
      </section>

      {usage.plan && (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          {[
            { label: "Your plan", value: `${rupees(usage.plan.monthly_price)} / month` },
            { label: "Included replies", value: usage.plan.included.toLocaleString("en-IN") },
            { label: "Over the limit", value: `${usage.over.toLocaleString("en-IN")} replies`, warn: usage.over > 0 },
          ].map((t) => (
            <div key={t.label} className={cn(CARD, "p-4")}>
              <div className="text-xs text-ink-muted">{t.label}</div>
              <div className={cn("mt-1 text-xl font-semibold tabular-nums", t.warn ? "text-danger" : "text-ink")}>{t.value}</div>
            </div>
          ))}
        </div>
      )}
      {usage.over > 0 && (
        <p className="text-sm text-ink-secondary">
          Your agents keep answering over the limit. Replies past the included number are billed separately.
        </p>
      )}

      {/* Operations reliability table (real Connected API data; AI costs gated off pending Prem's decision) */}
      <section className={CARD} aria-labelledby="operations-title">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 id="operations-title" className="text-sm font-semibold text-ink">
            Operations (last {rangeDays} days)
          </h3>
          <Link href="/dashboard/agents/requests" className="text-xs font-medium text-primary hover:underline">
            Inspect requests →
          </Link>
        </div>
        <div className="mt-3 overflow-x-auto">
          <table className="w-full min-w-[520px] text-left text-sm">
            <thead className="border-b border-border-subtle text-xs text-ink-muted">
              <tr>
                <th className="py-2 pr-4 font-medium">Operation</th>
                <th className="py-2 pr-4 font-medium">Requests</th>
                <th className="py-2 pr-4 font-medium">Success rate</th>
                <th className="py-2 pr-4 font-medium">Median / p95</th>
                {SHOW_CLIENT_AI_COSTS && <th className="py-2 font-medium">Cost / 1,000</th>}
              </tr>
            </thead>
            <tbody className="divide-y divide-border-subtle text-xs">
              <tr>
                <td className="py-2.5 pr-4 font-medium text-ink">Connected API calls</td>
                <td className="py-2.5 pr-4 tabular-nums text-ink-secondary">
                  {analytics
                    ? `${analytics.total.toLocaleString("en-IN")}${analytics.capped ? "+" : ""}`
                    : calls30d
                      ? `${calls30d.total.toLocaleString("en-IN")}${calls30d.capped ? "+" : ""}`
                      : "—"}
                </td>
                <td className="py-2.5 pr-4 tabular-nums text-ink-secondary">
                  {analytics?.success_rate != null ? `${(analytics.success_rate * 100).toFixed(1)}%` : "—"}
                </td>
                <td className="py-2.5 pr-4 tabular-nums text-ink-secondary">
                  {analytics?.median_ms != null
                    ? `${formatMs(analytics.median_ms)}${analytics.p95_ms != null ? ` / ${formatMs(analytics.p95_ms)}` : ""}`
                    : calls30d?.median_ms != null
                      ? formatMs(calls30d.median_ms)
                      : "—"}
                </td>
                {SHOW_CLIENT_AI_COSTS && <td className="py-2.5 text-ink-muted">—</td>}
              </tr>
            </tbody>
          </table>
        </div>
        <p className="mt-2 text-[11px] text-ink-muted">
          Playground test usage stays separate from Connected API metrics. Provider pricing is managed in the operator console.
        </p>
      </section>

      {analytics && hasMeasuredDiagnostics(analytics) && (
        <div className="grid gap-4 lg:grid-cols-2">
          <section className={CARD} aria-labelledby="stage-latency-heading">
            <h3 id="stage-latency-heading" className="text-sm font-semibold text-ink">
              Stage latency (last {rangeDays} days)
            </h3>
            <p className="mt-0.5 text-xs text-ink-secondary">
              Measured across {analytics.measured_requests.toLocaleString("en-IN")} requests with diagnostics. Unmeasured stages are never estimated.
            </p>
            <dl className="mt-3 divide-y divide-border-subtle text-xs">
              {(
                [
                  ["extraction", "Extraction"],
                  ["embedding", "Embedding"],
                  ["memory_retrieval", "Memory retrieval"],
                  ["knowledge_retrieval", "Knowledge retrieval"],
                  ["reply_generation", "Reply generation"],
                  ["memory_write", "Memory write dispatch"],
                ] as const
              ).map(([key, label]) => {
                const st = analytics.stage_latency[key];
                return (
                  <div key={key} className="flex items-center justify-between gap-2 py-2">
                    <dt className="text-ink">{label}</dt>
                    <dd className="tabular-nums text-ink-secondary">
                      {st
                        ? `${formatMs(st.median_ms ?? st.mean_ms)} median · ${formatMs(st.p95_ms ?? st.mean_ms)} p95 (${st.count})`
                        : "Not measured"}
                    </dd>
                  </div>
                );
              })}
            </dl>
          </section>

          <section className={CARD} aria-labelledby="failure-breakdown-heading">
            <h3 id="failure-breakdown-heading" className="text-sm font-semibold text-ink">
              Failure breakdown (last {rangeDays} days)
            </h3>
            <p className="mt-0.5 text-xs text-ink-secondary">
              Recorded failure codes and failed pipeline stages across Connected API calls.
            </p>
            {Object.keys(analytics.failure_codes).length === 0 && Object.keys(analytics.failed_stages).length === 0 ? (
              <p className="mt-3 text-xs text-ink-muted">No recorded stage or error-code failures in this range.</p>
            ) : (
              <div className="mt-3 space-y-3 text-xs">
                {Object.keys(analytics.failed_stages).length > 0 && (
                  <div>
                    <h4 className="mb-1 font-semibold text-ink">By stage</h4>
                    <ul className="space-y-1">
                      {Object.entries(analytics.failed_stages).map(([stage, count]) => (
                        <li key={stage} className="flex justify-between gap-2">
                          <span className="font-mono text-ink-secondary">{stage}</span>
                          <span className="tabular-nums font-semibold text-danger">{count}</span>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
                {Object.keys(analytics.failure_codes).length > 0 && (
                  <div>
                    <h4 className="mb-1 font-semibold text-ink">By failure code</h4>
                    <ul className="space-y-1">
                      {Object.entries(analytics.failure_codes).map(([code, count]) => (
                        <li key={code} className="flex justify-between gap-2">
                          <span className="font-mono text-ink-secondary">{code}</span>
                          <span className="tabular-nums font-semibold text-danger">{count}</span>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            )}
          </section>
        </div>
      )}

      {analytics && analytics.by_agent.length > 0 && (
        <section className={CARD} aria-labelledby="by-agent-analytics-heading">
          <h3 id="by-agent-analytics-heading" className="text-sm font-semibold text-ink">
            Per-agent performance (last {rangeDays} days)
          </h3>
          <div className="mt-3 overflow-x-auto">
            <table className="w-full min-w-[500px] text-left text-xs">
              <thead className="border-b border-border-subtle text-ink-muted">
                <tr>
                  <th className="py-2 pr-3 font-medium">Character</th>
                  <th className="py-2 pr-3 font-medium">Requests</th>
                  <th className="py-2 pr-3 font-medium">Errors</th>
                  <th className="py-2 pr-3 font-medium">Success rate</th>
                  <th className="py-2 font-medium">Median / p95</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border-subtle">
                {analytics.by_agent.map((a) => (
                  <tr key={a.companion_id ?? a.name}>
                    <td className="py-2 pr-3 font-medium text-ink">{a.name}</td>
                    <td className="py-2 pr-3 tabular-nums text-ink-secondary">{a.requests.toLocaleString("en-IN")}</td>
                    <td className="py-2 pr-3 tabular-nums text-ink-secondary">{a.errors.toLocaleString("en-IN")}</td>
                    <td className="py-2 pr-3 tabular-nums text-ink-secondary">
                      {a.success_rate != null ? `${(a.success_rate * 100).toFixed(1)}%` : "—"}
                    </td>
                    <td className="py-2 tabular-nums text-ink-secondary">
                      {a.median_ms != null
                        ? `${formatMs(a.median_ms)}${a.p95_ms != null ? ` / ${formatMs(a.p95_ms)}` : ""}`
                        : "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      <UsageDiagnostics log={calls30d} />

      <section className={CARD} aria-labelledby="per-day">
        <h3 id="per-day" className="mb-3 text-sm font-semibold text-ink">Replies per day</h3>
        {bars.length === 0 || bars.every((b) => b.count === 0) ? (
          <p className="text-sm text-ink-secondary">No replies yet this cycle. They show up here once your app or site talks to a character.</p>
        ) : (
          <>
            <div className="flex h-32 items-end gap-1" role="img" aria-label={bars.map((b) => `${b.date}: ${b.count}`).join("; ")}>
              {bars.map((b) => (
                <div key={b.date} className="flex h-full min-w-0 flex-1 flex-col justify-end" title={`${shortDate(b.date)}: ${b.count}`}>
                  <div className="w-full rounded-t bg-primary" style={{ height: `${(b.count / max) * 100}%` }} />
                </div>
              ))}
            </div>
            <div className="mt-2 flex justify-between text-xs text-ink-muted">
              <span>{shortDate(bars[0].date)}</span>
              <span>{shortDate(bars[bars.length - 1].date)}</span>
            </div>
          </>
        )}
        {characters.length > 0 && (
          <ul className="mt-4 divide-y divide-border-subtle border-t border-border-subtle text-sm">
            {characters.map((c) => (
              <li key={c.name} className="flex justify-between py-2">
                <span className="text-ink">{c.name}</span>
                <span className="tabular-nums text-ink-secondary">{c.count.toLocaleString("en-IN")}</span>
              </li>
            ))}
          </ul>
        )}
        <Pagination page={characterPages.page} total={characterPages.total} onPageChange={characterPages.setPage} noun="characters" className="mt-2 border-t-0 px-0 py-2" />
        {usage.capped && <p className="mt-2 text-xs text-ink-muted">The chart shows the latest 20,000 replies.</p>}
      </section>

      {settingsScreen && (
      <section className={CARD} aria-labelledby="writer-compare-title">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 id="writer-compare-title" className="text-sm font-semibold text-ink">Writer comparison</h3>
          <Link href="/dashboard/agents/playground" className="text-xs font-medium text-primary hover:underline">
            Compare in Playground →
          </Link>
        </div>
        <p className="mt-1.5 text-xs text-ink-secondary">
          Only matched evaluations appear here. Compare different memory writers, reply models, and extraction instructions side by side in Playground.
        </p>
      </section>
      )}
    </div>
  );
}
