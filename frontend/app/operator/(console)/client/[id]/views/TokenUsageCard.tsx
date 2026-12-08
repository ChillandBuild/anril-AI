"use client";
import { formatDate } from "@/lib/utils";
import { useEffect, useState } from "react";
import { Cpu } from "lucide-react";
import { ResponsiveContainer, BarChart, Bar, XAxis, YAxis, Tooltip, CartesianGrid } from "recharts";
import { API_URL, getAuthHeaders } from "@/lib/api";
import { fmt, fmtCost, isoDaysAgo, PROVIDER_LABELS } from "../../../ai-spend/format";

async function apiFetch<T>(path: string): Promise<T> {
  const auth = await getAuthHeaders();
  const res = await fetch(`${API_URL}${path}`, { headers: { "Content-Type": "application/json", ...auth } });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error((body as { detail?: string }).detail || "Request failed");
  }
  const json = await res.json();
  return ((json as { data?: T }).data ?? json) as T;
}

interface TokenTotals {
  calls: number;
  input_tokens: number;
  output_tokens: number;
  estimated_cost: number;
  has_unrated: boolean;
}

interface FeatureUsage extends TokenTotals {
  purpose: string;
}

interface ModelUsage extends TokenTotals {
  provider: string;
  model: string;
}

interface DailyUsage {
  date: string;
  input_tokens: number;
  output_tokens: number;
}

interface UnratedModel {
  provider: string;
  model: string;
}

/** Embedding calls (search indexing): input tokens only, kept out of every LLM number above. */
interface EmbeddingUsage {
  calls: number;
  input_tokens: number;
  estimated_cost: number;
  has_unrated: boolean;
}

interface TokenUsageData {
  totals: TokenTotals;
  embeddings?: EmbeddingUsage;
  by_feature: FeatureUsage[];
  by_model: ModelUsage[];
  daily: DailyUsage[];
  unrated_models: UnratedModel[];
}

const PURPOSE_LABELS: Record<string, string> = {
  ai_reply: "AI Replies",
  scoring: "Lead Scoring",
  call_analysis: "Call Analysis",
  coaching_digest: "Coaching Digest",
  coaching: "On-Demand Coaching Tip",
  ai_tune: "AI Tuning",
  pre_call_brief: "Pre-Call Brief",
  conversation_compaction: "Conversation Compaction",
  speech_to_text: "Speech-to-Text",
  call_transcription: "Call Transcription",
  doc_digitization: "Knowledge Doc Digitization",
  voice_reply_tts: "Voice Reply (TTS)",
};

type Range = "30" | "90" | "all" | "custom";

const MIN_BAR_WIDTH = 28;

function FeatureBar({ item, maxTotal }: { item: FeatureUsage; maxTotal: number }) {
  const total = item.input_tokens + item.output_tokens;
  const pct = maxTotal > 0 ? Math.max(3, Math.round((total / maxTotal) * 100)) : 0;
  return (
    <div className="grid grid-cols-[130px_1fr_84px] items-center gap-3 py-1.5">
      <span className="truncate text-sm font-medium text-ink">{PURPOSE_LABELS[item.purpose] || item.purpose}</span>
      <div className="h-3.5 rounded bg-surface-mid">
        <div className="h-full rounded bg-primary/80" style={{ width: `${pct}%` }} />
      </div>
      <span className="text-right font-mono text-xs text-ink-secondary">{fmt(total)}</span>
    </div>
  );
}

export function TokenUsageCard({ tenantId }: { tenantId: string }) {
  const [range, setRange] = useState<Range>("30");
  const [fromDate, setFromDate] = useState(() => isoDaysAgo(30));
  const [toDate, setToDate] = useState(() => isoDaysAgo(0));
  const [data, setData] = useState<TokenUsageData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const customRangeInvalid = range === "custom" && (!fromDate || !toDate || fromDate > toDate);

  useEffect(() => {
    if (customRangeInvalid) return;
    setLoading(true);
    setError(null);
    const query =
      range === "all" ? "all_time=true"
      : range === "custom" ? `from_date=${fromDate}&to_date=${toDate}`
      : `range_days=${range}`;
    apiFetch<TokenUsageData>(`/api/v1/operator/clients/${tenantId}/token-usage?${query}`)
      .then(setData)
      .catch(e => setError(e instanceof Error ? e.message : "Failed to load"))
      .finally(() => setLoading(false));
  }, [tenantId, range, fromDate, toDate, customRangeInvalid]);

  const totals = data?.totals ?? { calls: 0, input_tokens: 0, output_tokens: 0, estimated_cost: 0, has_unrated: false };
  const totalTokens = totals.input_tokens + totals.output_tokens;
  const emb = data?.embeddings;   // absent from an older backend
  const avgPerCall = totals.calls > 0 ? Math.round(totalTokens / totals.calls) : 0;
  const maxFeatureTotal = Math.max(0, ...(data?.by_feature ?? []).map(f => f.input_tokens + f.output_tokens));

  return (
    <div className="bg-white rounded-card border border-border p-5 shadow-sm">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3 className="flex items-center gap-2 text-sm font-semibold text-ink">
            <Cpu size={16} className="text-ink-muted" /> Token Consumption
          </h3>
          <p className="mt-0.5 text-xs text-ink-muted">Provider-reported usage across every AI feature, on this client&apos;s own API keys</p>
        </div>
        <div className="flex flex-col items-end gap-2">
          <div className="inline-flex rounded-lg bg-surface-mid p-0.5">
            {(["30", "90", "all", "custom"] as Range[]).map(r => (
              <button
                key={r}
                onClick={() => setRange(r)}
                className={`rounded-md px-2.5 py-1 text-xs font-semibold transition ${
                  range === r ? "bg-white text-ink shadow-sm" : "text-ink-secondary"
                }`}
              >
                {r === "30" ? "30 days" : r === "90" ? "90 days" : r === "all" ? "All time" : "Custom"}
              </button>
            ))}
          </div>
          {range === "custom" && (
            <div className="flex items-center gap-2">
              <input
                type="date"
                value={fromDate}
                max={toDate}
                onChange={e => setFromDate(e.target.value)}
                className="rounded-md border border-border px-2 py-1 text-xs font-mono focus:border-primary focus:outline-none"
              />
              <span className="text-xs text-ink-muted">to</span>
              <input
                type="date"
                value={toDate}
                min={fromDate}
                max={isoDaysAgo(0)}
                onChange={e => setToDate(e.target.value)}
                className="rounded-md border border-border px-2 py-1 text-xs font-mono focus:border-primary focus:outline-none"
              />
            </div>
          )}
          {customRangeInvalid && (
            <p className="text-[11px] text-danger">Pick a &ldquo;to&rdquo; date on or after &ldquo;from&rdquo;.</p>
          )}
        </div>
      </div>

      {error && <p className="rounded-lg bg-red-50 p-3 text-xs text-danger">{error}</p>}

      {!error && loading && <p className="py-6 text-center text-sm text-ink-muted">Loading…</p>}

      {!error && !loading && totalTokens === 0 && (
        <p className="py-6 text-center text-sm text-ink-muted">No LLM usage recorded in this window.</p>
      )}

      {!error && !loading && !!data && totals.has_unrated && (
        <div className="mb-4 flex items-center gap-2 rounded-xl border border-warning/25 bg-warning-bg px-3 py-2 text-xs text-ink">
          <span>⚠</span>
          <span>
            <strong className="text-warning">{data.unrated_models.length} model{data.unrated_models.length === 1 ? "" : "s"}</strong> without a configured cost rate — estimated cost below is incomplete.
          </span>
        </div>
      )}

      {!error && !loading && totalTokens > 0 && data && (
        <>
          <div className="mb-5 grid grid-cols-2 gap-3 md:grid-cols-5">
            <div className="rounded-xl border border-border-subtle bg-background p-3">
              <p className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">Est. cost</p>
              <p className="mt-1 font-mono text-xl font-bold text-ink">
                {fmtCost(totals.estimated_cost)}
                {totals.has_unrated && <span className="ml-1 text-sm font-semibold text-warning">*</span>}
              </p>
            </div>
            <div className="rounded-xl border border-border-subtle bg-background p-3">
              <p className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">Total tokens</p>
              <p className="mt-1 font-mono text-xl font-bold text-ink">{fmt(totalTokens)}</p>
            </div>
            <div className="rounded-xl border border-border-subtle bg-background p-3">
              <p className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">Input / Output</p>
              <p className="mt-1 font-mono text-xl font-bold text-ink">
                {fmt(totals.input_tokens)} <span className="text-sm font-medium text-ink-muted">/</span> {fmt(totals.output_tokens)}
              </p>
            </div>
            <div className="rounded-xl border border-border-subtle bg-background p-3">
              <p className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">LLM calls</p>
              <p className="mt-1 font-mono text-xl font-bold text-ink">{totals.calls.toLocaleString("en-IN")}</p>
            </div>
            <div className="rounded-xl border border-border-subtle bg-background p-3">
              <p className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">Avg tokens / call</p>
              <p className="mt-1 font-mono text-xl font-bold text-ink">{fmt(avgPerCall)}</p>
            </div>
          </div>

          {data.daily.length > 0 && (
            <div className="mb-5" role="img" aria-label="Daily token consumption">
              <p className="mb-2 text-[11px] font-bold uppercase tracking-wide text-ink-muted">Daily tokens</p>
              <div className="overflow-x-auto">
                <div style={{ width: "100%", minWidth: `${data.daily.length * MIN_BAR_WIDTH}px` }}>
                  <ResponsiveContainer width="100%" height={140}>
                    <BarChart data={data.daily} margin={{ top: 4, right: 4, bottom: 0, left: -20 }}>
                      <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9" />
                      <XAxis
                        dataKey="date"
                        tick={{ fontSize: 10, fill: "#94a3b8" }}
                        tickFormatter={(d: string) => formatDate(new Date(d), { short: true })}
                      />
                      <YAxis tick={{ fontSize: 10, fill: "#94a3b8" }} tickFormatter={fmt} allowDecimals={false} />
                      <Tooltip
                        contentStyle={{ fontSize: 12, borderRadius: 8, border: "1px solid #e2e8f0" }}
                        labelFormatter={(d) => formatDate(new Date(String(d)))}
                        formatter={(value, name) => [fmt(Number(value) || 0), name === "input_tokens" ? "Input" : "Output"]}
                      />
                      <Bar dataKey="input_tokens" stackId="tokens" fill="var(--primary-800)" radius={[0, 0, 0, 0]} name="input_tokens" />
                      <Bar dataKey="output_tokens" stackId="tokens" fill="var(--primary-400)" radius={[4, 4, 0, 0]} name="output_tokens" />
                    </BarChart>
                  </ResponsiveContainer>
                </div>
              </div>
            </div>
          )}

          {data.by_feature.length > 0 && (
            <div className="mb-5">
              <p className="mb-1 text-[11px] font-bold uppercase tracking-wide text-ink-muted">By feature</p>
              <div className="divide-y divide-border-subtle">
                {data.by_feature.map(f => <FeatureBar key={f.purpose} item={f} maxTotal={maxFeatureTotal} />)}
              </div>
            </div>
          )}

          {data.by_model.length > 0 && (
            <div>
              <p className="mb-1 text-[11px] font-bold uppercase tracking-wide text-ink-muted">By model</p>
              <div className="overflow-x-auto">
                <table className="w-full text-xs">
                  <thead>
                    <tr className="text-left text-[10px] font-bold uppercase tracking-wide text-ink-muted">
                      <th className="pb-1.5 pr-3">Model</th>
                      <th className="pb-1.5 pr-3">Provider</th>
                      <th className="pb-1.5 pr-3 text-right">Calls</th>
                      <th className="pb-1.5 pr-3 text-right">Input</th>
                      <th className="pb-1.5 pr-3 text-right">Output</th>
                      <th className="pb-1.5 text-right">Est. cost</th>
                    </tr>
                  </thead>
                  <tbody className="font-mono">
                    {data.by_model.map(m => (
                      <tr key={`${m.provider}:${m.model}`} className="border-t border-border-subtle">
                        <td className="py-1.5 pr-3 font-semibold text-ink">{m.model}</td>
                        <td className="py-1.5 pr-3">
                          <span className="rounded-md bg-surface-mid px-1.5 py-0.5 text-[10px] font-semibold text-ink-secondary">
                            {PROVIDER_LABELS[m.provider] || m.provider}
                          </span>
                        </td>
                        <td className="py-1.5 pr-3 text-right text-ink-secondary">{m.calls.toLocaleString("en-IN")}</td>
                        <td className="py-1.5 pr-3 text-right text-ink-secondary">{fmt(m.input_tokens)}</td>
                        <td className="py-1.5 pr-3 text-right text-ink-secondary">{fmt(m.output_tokens)}</td>
                        <td className="py-1.5 text-right text-ink-secondary">
                          {m.has_unrated ? <span className="text-ink-muted">no rate set</span> : fmtCost(m.estimated_cost)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          <p className="mt-4 border-t border-border-subtle pt-3 text-[11px] leading-relaxed text-ink-muted">
            Token counts are read from the usage block each provider returns with every response — no estimation.
            Estimated cost is computed from admin-set rates and may not exactly match your provider invoice.
          </p>
        </>
      )}

      {!error && !loading && emb && emb.calls > 0 && (
        <div className="mt-4 flex flex-wrap items-baseline gap-x-4 gap-y-1 rounded-xl border border-border-subtle bg-background px-3 py-2.5 text-xs">
          <span className="font-bold uppercase tracking-wide text-ink-muted">Embeddings</span>
          <span className="font-mono text-ink">{fmt(emb.input_tokens)} tokens</span>
          <span className="font-mono text-ink">{emb.calls.toLocaleString("en-IN")} calls</span>
          <span className="font-mono text-ink">
            {emb.estimated_cost > 0 || !emb.has_unrated ? fmtCost(emb.estimated_cost) : <span className="text-ink-muted">no rate set</span>}
            {emb.has_unrated && emb.estimated_cost > 0 && <span className="ml-0.5 text-warning" title="Some embedding models have no cost rate yet">*</span>}
          </span>
          <span className="text-ink-muted">search indexing, not in the totals above</span>
        </div>
      )}
    </div>
  );
}
