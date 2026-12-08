"use client";
import { formatDate } from "@/lib/utils";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { Cpu, TrendingUp, TrendingDown } from "lucide-react";
import { ResponsiveContainer, BarChart, Bar, XAxis, YAxis, Tooltip, CartesianGrid } from "recharts";
import { operatorFetch } from "@/lib/operator";
import { RateManagementPanel } from "./RateManagementPanel";
import { fmt, fmtCost, isoDaysAgo, PROVIDER_LABELS } from "./format";

interface FleetTotals {
  calls: number;
  input_tokens: number;
  output_tokens: number;
  estimated_cost: number;
  has_unrated: boolean;
  /** Rupees vs the previous window of the same length. */
  trend_pct: number | null;
  /** Tokens vs the previous window of the same length. */
  token_trend_pct: number | null;
}

interface ProviderUsage {
  provider: string;
  calls: number;
  input_tokens: number;
  output_tokens: number;
  estimated_cost: number;
  has_unrated: boolean;
}

interface FeatureUsage {
  purpose: string;
  calls: number;
  input_tokens: number;
  output_tokens: number;
  estimated_cost: number;
  has_unrated: boolean;
}

interface DailyUsage {
  date: string;
  [provider: string]: string | number;
}

interface LeaderboardRow {
  tenant_id: string;
  tenant_name: string;
  calls: number;
  input_tokens: number;
  output_tokens: number;
  estimated_cost: number;
  has_unrated: boolean;
  share_of_fleet: number;
  trend_pct: number | null;
  embed_tokens?: number;
  embed_cost?: number;
  embed_has_unrated?: boolean;
  by_product?: Record<Product, ProductCell>;   // optional: an older backend omits it
}

/** LLM usage split by product: Anril Sales, Anril Agents (companion) and the team's own test runs. */
type Product = "sales" | "agents" | "testing";

interface ProductCell {
  tokens: number;
  estimated_cost: number;
  has_unrated: boolean;
}

interface ProductTotals extends ProductCell {
  calls: number;
  clients: number;
  share_of_cost: number;
  /** Rupees vs the previous window of the same length. */
  trend_pct: number | null;
}

const PRODUCTS: { key: Product; label: string; hint: string }[] = [
  { key: "sales", label: "Anril Sales", hint: "Anril Sales: WhatsApp replies, lead scoring, calls" },
  { key: "agents", label: "Anril Agents", hint: "Anril Agents: companion characters" },
  { key: "testing", label: "Testing", hint: "Your own evals and simulations" },
];

/** Embedding calls (search indexing), kept out of every LLM number on this page. */
interface EmbeddingUsage {
  totals: Omit<FleetTotals, "token_trend_pct">;
  by_purpose: FeatureUsage[];
  by_provider: ProviderUsage[];
}

interface FleetData {
  totals: FleetTotals;
  active_clients: number;
  total_clients: number;
  by_provider: ProviderUsage[];
  by_feature: FeatureUsage[];
  daily: DailyUsage[];
  leaderboard: LeaderboardRow[];
  embeddings?: EmbeddingUsage;  // optional: an older backend omits it
  by_product?: Record<Product, ProductTotals>;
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

const EMBED_PURPOSE_LABELS: Record<string, string> = {
  embed_knowledge: "Knowledge & catalog search",
  embed_companion: "Companion memory & knowledge",
};

// Fixed categorical order — validated for CVD-safe separation and contrast
// against the console's white/cream surface (never reuse success/warning/danger).
const PROVIDER_ORDER = ["groq", "gemini", "openai", "sarvam"] as const;
const PROVIDER_COLORS: Record<string, string> = {
  groq: "var(--primary-600)",
  gemini: "#0891b2",
  openai: "#c2650a",
  sarvam: "#a1276b",
};
type Range = "30" | "90" | "all" | "custom";

const MIN_BAR_WIDTH = 28;

function TrendBadge({ pct }: { pct: number | null }) {
  if (pct === null) return <span className="text-ink-muted">—</span>;
  const up = pct >= 0;
  const Icon = up ? TrendingUp : TrendingDown;
  return (
    <span className={`inline-flex items-center gap-1 font-semibold ${up ? "text-danger" : "text-success"}`}>
      <Icon size={12} /> {Math.abs(pct)}%
    </span>
  );
}

export default function AiSpendPage() {
  const [range, setRange] = useState<Range>("90");
  const [fromDate, setFromDate] = useState(() => isoDaysAgo(30));
  const [toDate, setToDate] = useState(() => isoDaysAgo(0));
  const [data, setData] = useState<FleetData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [ratesVersion, setRatesVersion] = useState(0);

  const customRangeInvalid = range === "custom" && (!fromDate || !toDate || fromDate > toDate);

  const load = useCallback(() => {
    if (customRangeInvalid) return;
    setLoading(true);
    setError(null);
    const query =
      range === "all" ? "all_time=true"
      : range === "custom" ? `from_date=${fromDate}&to_date=${toDate}`
      : `range_days=${range}`;
    operatorFetch<{ data: FleetData }>(`/api/v1/operator/token-usage/fleet?${query}`)
      .then(res => setData(res.data))
      .catch(e => setError(e instanceof Error ? e.message : "Failed to load"))
      .finally(() => setLoading(false));
  }, [range, fromDate, toDate, customRangeInvalid]);

  useEffect(() => { load(); }, [load, ratesVersion]);

  const totals = data?.totals ?? { calls: 0, input_tokens: 0, output_tokens: 0, estimated_cost: 0, has_unrated: false, trend_pct: null, token_trend_pct: null };
  const totalTokens = totals.input_tokens + totals.output_tokens;
  const providersPresent = PROVIDER_ORDER.filter(p => (data?.by_provider ?? []).some(row => row.provider === p));
  // Products shown in the card and the client list: none from an older backend; Testing only when there were test runs.
  const byProduct = data?.by_product;
  const shownProducts = byProduct ? PRODUCTS.filter(p => p.key !== "testing" || (byProduct.testing?.calls ?? 0) > 0) : [];
  const maxFeatureTotal = Math.max(0, ...(data?.by_feature ?? []).map(f => f.input_tokens + f.output_tokens));

  return (
    <div className="mx-auto max-w-6xl px-6 py-6">
      <div className="mb-5 flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-bold text-ink">
            <Cpu size={20} className="text-ink-muted" /> AI Spend
          </h1>
          <p className="mt-1 max-w-xl text-sm text-ink-muted">
            Fleet-wide token consumption and estimated cost across every client — you fund every provider account, so this is where you see who&apos;s costing you the most.
          </p>
        </div>
        <div className="flex flex-col items-end gap-2">
          <div className="inline-flex rounded-lg bg-surface-mid p-0.5">
            {(["30", "90", "all", "custom"] as Range[]).map(r => (
              <button
                key={r}
                onClick={() => setRange(r)}
                className={`rounded-md px-3 py-1.5 text-xs font-semibold transition ${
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

      {error && <p className="rounded-lg bg-red-50 p-3 text-sm text-danger">{error}</p>}
      {!error && loading && <p className="py-10 text-center text-sm text-ink-muted">Loading…</p>}

      {!error && !loading && data && (
        <>
          {totals.has_unrated && (
            <div className="mb-4 flex flex-wrap items-center gap-2 rounded-xl border border-warning/25 bg-warning-bg px-3.5 py-2.5 text-xs text-ink">
              <span>⚠</span>
              <span>
                Some models don&apos;t have a cost rate configured yet — estimated cost below may be incomplete.
              </span>
              <a href="#rates" className="ml-auto font-semibold text-primary">Set rates →</a>
            </div>
          )}

          <div className="mb-5 grid grid-cols-2 gap-3 md:grid-cols-4">
            <div className="rounded-xl border border-border bg-white p-3.5 shadow-sm">
              <p className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">Est. total cost</p>
              <p className="mt-1 font-mono text-2xl font-bold text-ink">
                {fmtCost(totals.estimated_cost)}{totals.has_unrated && <span className="ml-1 text-base font-semibold text-warning">*</span>}
              </p>
              <p className="mt-0.5 text-xs text-ink-muted"><TrendBadge pct={totals.trend_pct} /> cost vs prior period</p>
            </div>
            <div className="rounded-xl border border-border bg-white p-3.5 shadow-sm">
              <p className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">Total tokens</p>
              <p className="mt-1 font-mono text-2xl font-bold text-ink">{fmt(totalTokens)}</p>
              <p className="mt-0.5 text-xs text-ink-muted">
                <TrendBadge pct={totals.token_trend_pct} /> vs prior · {providersPresent.length} provider{providersPresent.length === 1 ? "" : "s"}
              </p>
            </div>
            <div className="rounded-xl border border-border bg-white p-3.5 shadow-sm">
              <p className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">Total LLM calls</p>
              <p className="mt-1 font-mono text-2xl font-bold text-ink">{totals.calls.toLocaleString("en-IN")}</p>
            </div>
            <div className="rounded-xl border border-border bg-white p-3.5 shadow-sm">
              <p className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">Active clients</p>
              <p className="mt-1 font-mono text-2xl font-bold text-ink">
                {data.active_clients}<span className="text-base font-semibold text-ink-muted"> / {data.total_clients}</span>
              </p>
              <p className="mt-0.5 text-xs text-ink-muted">used any AI feature this window</p>
            </div>
          </div>

          {byProduct && <ProductCard products={byProduct} shown={shownProducts} overall={totals.estimated_cost} overallUnrated={totals.has_unrated} />}

          <div className="mb-5 grid grid-cols-1 gap-5 lg:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
            <div className="rounded-card border border-border bg-white p-5 shadow-sm">
              <p className="mb-3 text-[11px] font-bold uppercase tracking-wide text-ink-muted">Fleet tokens by day, by provider</p>
              {data.daily.length > 0 ? (
                <>
                  <div className="overflow-x-auto" role="img" aria-label="Daily fleet-wide token consumption stacked by provider">
                    <div style={{ width: "100%", minWidth: `${data.daily.length * MIN_BAR_WIDTH}px` }}>
                      <ResponsiveContainer width="100%" height={200}>
                        <BarChart data={data.daily} margin={{ top: 4, right: 4, bottom: 0, left: -20 }}>
                          <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9" />
                          <XAxis
                            dataKey="date"
                            tick={{ fontSize: 10, fill: "#94a3b8" }}
                            tickFormatter={(d) => formatDate(new Date(String(d)), { short: true })}
                          />
                          <YAxis tick={{ fontSize: 10, fill: "#94a3b8" }} tickFormatter={fmt} allowDecimals={false} />
                          <Tooltip
                            contentStyle={{ fontSize: 12, borderRadius: 8, border: "1px solid #e2e8f0" }}
                            labelFormatter={(d) => formatDate(new Date(String(d)))}
                            formatter={(value, name) => [fmt(Number(value) || 0), PROVIDER_LABELS[String(name)] || String(name)]}
                          />
                          {providersPresent.map(p => (
                            <Bar key={p} dataKey={p} stackId="tokens" fill={PROVIDER_COLORS[p]} name={p} radius={p === providersPresent[providersPresent.length - 1] ? [4, 4, 0, 0] : [0, 0, 0, 0]} />
                          ))}
                        </BarChart>
                      </ResponsiveContainer>
                    </div>
                  </div>
                  <div className="mt-2 flex flex-wrap gap-4">
                    {providersPresent.map(p => (
                      <span key={p} className="flex items-center gap-1.5 text-xs font-semibold text-ink-secondary">
                        <span className="inline-block h-2.5 w-2.5 rounded-full" style={{ background: PROVIDER_COLORS[p] }} />
                        {PROVIDER_LABELS[p]}
                      </span>
                    ))}
                  </div>
                </>
              ) : (
                <p className="py-10 text-center text-sm text-ink-muted">No usage recorded in this window.</p>
              )}
            </div>

            <div className="rounded-card border border-border bg-white p-5 shadow-sm">
              <p className="mb-3 text-[11px] font-bold uppercase tracking-wide text-ink-muted">Tokens by provider</p>
              {data.by_provider.length > 0 ? (
                <div className="space-y-2.5">
                  {data.by_provider.map(p => {
                    const providerTokens = p.input_tokens + p.output_tokens;
                    const pct = totalTokens > 0 ? Math.round((providerTokens / totalTokens) * 100) : 0;
                    return (
                      <div key={p.provider} className="grid grid-cols-[84px_1fr_40px] items-center gap-2.5">
                        <span className="flex items-center gap-1.5 text-xs font-bold text-ink">
                          <span className="inline-block h-2 w-2 rounded-full" style={{ background: PROVIDER_COLORS[p.provider] }} />
                          {PROVIDER_LABELS[p.provider] || p.provider}
                        </span>
                        <div className="h-2.5 rounded-full bg-surface-mid">
                          <div className="h-full rounded-full" style={{ width: `${pct}%`, background: PROVIDER_COLORS[p.provider] }} />
                        </div>
                        <span className="text-right font-mono text-xs text-ink-secondary">{pct}%</span>
                      </div>
                    );
                  })}
                </div>
              ) : (
                <p className="py-6 text-center text-sm text-ink-muted">No usage recorded.</p>
              )}
            </div>
          </div>

          {data.embeddings && <EmbeddingsCard emb={data.embeddings} />}

          <div className="mb-5 rounded-card border border-border bg-white p-5 shadow-sm">
            <div className="mb-3 flex items-center justify-between">
              <p className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">Clients by spend</p>
              <span className="text-xs text-ink-muted">{data.leaderboard.length} of {data.total_clients} shown</span>
            </div>
            {data.leaderboard.length > 0 ? (
              <div className="overflow-x-auto">
                <table className="w-full text-xs">
                  <thead>
                    <tr className="text-left text-[10px] font-bold uppercase tracking-wide text-ink-muted">
                      <th className="w-8 pb-2"></th>
                      <th className="pb-2">Client</th>
                      <th className="pb-2 text-right">Tokens</th>
                      <th className="pb-2 text-right">Est. cost</th>
                      {shownProducts.map(p => (
                        <th key={p.key} className="pb-2 pl-3 text-right" title={p.hint}>{p.label.replace("Anril ", "")}</th>
                      ))}
                      <th className="pb-2 text-right" title="Embedding tokens, not counted in Tokens or Share">Embeddings</th>
                      <th className="pb-2 pl-3" title="Share of the fleet's LLM tokens">Token share</th>
                      <th className="pb-2 text-right" title="Tokens vs the previous window">Token trend</th>
                      <th className="pb-2"></th>
                    </tr>
                  </thead>
                  <tbody className="font-mono">
                    {data.leaderboard.map((row, i) => (
                      <tr key={row.tenant_id} className="border-t border-border-subtle hover:bg-background">
                        <td className="py-2">
                          <span className="inline-flex h-5 w-5 items-center justify-center rounded-md bg-surface-mid text-[11px] font-bold text-ink-secondary">{i + 1}</span>
                        </td>
                        <td className="py-2 pr-3 font-sans font-semibold text-ink">{row.tenant_name}</td>
                        <td className="py-2 text-right text-ink-secondary">{row.calls > 0 ? fmt(row.input_tokens + row.output_tokens) : "—"}</td>
                        <td className="py-2 text-right text-ink-secondary">
                          {row.calls === 0 ? "—" : <ProductCost cost={row.estimated_cost} unrated={row.has_unrated} />}
                        </td>
                        {shownProducts.map(p => (
                          <td key={p.key} className="py-2 pl-3 text-right text-ink-secondary">
                            <ProductCellView cell={row.by_product?.[p.key]} />
                          </td>
                        ))}
                        <td className="py-2 text-right text-ink-muted">
                          {(row.embed_tokens ?? 0) > 0 ? (
                            <>
                              {fmt(row.embed_tokens ?? 0)}
                              <span className="block text-[10px]">{row.embed_has_unrated ? "no rate" : fmtCost(row.embed_cost ?? 0)}</span>
                            </>
                          ) : "—"}
                        </td>
                        <td className="py-2 pl-3">
                          <div className="flex items-center gap-2">
                            <div className="h-1.5 w-16 rounded-full bg-surface-mid">
                              <div className="h-full rounded-full bg-primary" style={{ width: `${Math.round(row.share_of_fleet * 100)}%` }} />
                            </div>
                            <span className="text-ink-secondary">{Math.round(row.share_of_fleet * 100)}%</span>
                          </div>
                        </td>
                        <td className="py-2 text-right"><TrendBadge pct={row.trend_pct} /></td>
                        <td className="py-2 text-right">
                          <Link href={`/operator/client/${row.tenant_id}?section=entitlements`} className="font-sans font-semibold text-primary hover:text-primary-dark">
                            View →
                          </Link>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="py-6 text-center text-sm text-ink-muted">No client usage recorded in this window.</p>
            )}
          </div>

          <div className="mb-5 rounded-card border border-border bg-white p-5 shadow-sm">
            <p className="mb-3 text-[11px] font-bold uppercase tracking-wide text-ink-muted">Tokens by feature, fleet-wide</p>
            {data.by_feature.length > 0 ? (
              <div className="divide-y divide-border-subtle">
                {data.by_feature.map(f => {
                  const total = f.input_tokens + f.output_tokens;
                  const pct = maxFeatureTotal > 0 ? Math.max(3, Math.round((total / maxFeatureTotal) * 100)) : 0;
                  return (
                    <div key={f.purpose} className="grid grid-cols-[160px_1fr_70px] items-center gap-3 py-1.5">
                      <span className="truncate text-sm font-medium text-ink">{PURPOSE_LABELS[f.purpose] || f.purpose}</span>
                      <div className="h-3 rounded bg-surface-mid"><div className="h-full rounded bg-primary/80" style={{ width: `${pct}%` }} /></div>
                      <span className="text-right font-mono text-xs text-ink-secondary">{fmt(total)}</span>
                    </div>
                  );
                })}
              </div>
            ) : (
              <p className="py-4 text-center text-sm text-ink-muted">No usage recorded.</p>
            )}
            <p className="mt-3 border-t border-border-subtle pt-2.5 text-[11px] text-ink-muted">
              Where your fleet&apos;s tokens actually go — independent of any one client, useful for deciding what to optimize product-wide.
            </p>
          </div>

          <div id="rates">
            <RateManagementPanel onSaved={() => setRatesVersion(v => v + 1)} />
          </div>
        </>
      )}
    </div>
  );
}

/** A product's cost, with an orange * when some of its models have no rate yet. */
function ProductCost({ cost, unrated }: { cost: number; unrated: boolean }) {
  if (unrated && cost === 0) return <span className="text-ink-muted">no rate</span>;
  return (
    <>
      {fmtCost(cost)}
      {unrated && <span className="ml-0.5 text-warning" title="Some models have no cost rate yet">*</span>}
    </>
  );
}

function ProductCellView({ cell }: { cell?: ProductCell }) {
  if (!cell || cell.tokens === 0) return <span className="text-ink-muted">—</span>;
  return (
    <>
      <ProductCost cost={cell.estimated_cost} unrated={cell.has_unrated} />
      <span className="block text-[10px] text-ink-muted">{fmt(cell.tokens)}</span>
    </>
  );
}

function ProductCard({ products, shown, overall, overallUnrated }: {
  products: Record<Product, ProductTotals>; shown: typeof PRODUCTS; overall: number; overallUnrated: boolean;
}) {
  return (
    <div className="mb-5 rounded-card border border-border bg-white p-5 shadow-sm">
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
        <p className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">Cost by product</p>
        <span className="text-xs text-ink-muted">
          Overall{" "}
          <span className="font-mono text-sm font-bold text-ink">
            {fmtCost(overall)}{overallUnrated && <span className="ml-0.5 text-warning">*</span>}
          </span>
        </span>
      </div>
      <div className="divide-y divide-border-subtle">
        {shown.map(({ key, label, hint }) => {
          const t = products[key];
          const pct = Math.round(t.share_of_cost * 100);
          const pctLabel = pct === 0 && t.share_of_cost > 0 ? "<1%" : `${pct}%`;   // never "0%" for real spend
          return (
            <div key={key} className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1.5 py-2.5 md:grid-cols-[140px_130px_minmax(0,1fr)_minmax(0,200px)_64px]">
              <span className="text-sm font-semibold text-ink" title={hint}>{label}</span>
              <span className="text-right font-mono text-sm font-bold text-ink md:text-left">
                <ProductCost cost={t.estimated_cost} unrated={t.has_unrated} />
              </span>
              <div className="col-span-2 flex items-center gap-2 md:col-span-1">
                <div className="h-2.5 flex-1 rounded bg-surface-mid">
                  <div className="h-full rounded bg-primary" style={{ width: `${t.estimated_cost > 0 ? Math.max(2, pct) : 0}%` }} />
                </div>
                <span className="w-9 text-right font-mono text-xs text-ink-secondary" title={t.has_unrated ? "Share of the rated cost: some models here have no rate yet" : "Share of the overall cost"}>{pctLabel}</span>
              </div>
              <span className="text-[11px] text-ink-muted">
                {fmt(t.tokens)} tokens · {t.clients} client{t.clients === 1 ? "" : "s"}
              </span>
              <span className="text-right text-xs" title="Cost vs the prior period"><TrendBadge pct={t.trend_pct} /></span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function EmbeddingsCard({ emb }: { emb: EmbeddingUsage }) {
  const t = emb.totals;
  const maxUse = Math.max(0, ...emb.by_purpose.map(f => f.input_tokens));
  return (
    <div className="mb-5 rounded-card border border-border bg-white p-5 shadow-sm">
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
        <p className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">Embeddings</p>
        <span className="text-xs text-ink-muted">Search indexing — not included in the totals above</span>
      </div>
      {t.calls > 0 ? (
        <div className="grid grid-cols-1 gap-5 md:grid-cols-[minmax(0,1fr)_minmax(0,1.6fr)]">
          <div className="grid grid-cols-3 gap-3">
            <div>
              <p className="text-[11px] font-semibold text-ink-muted">Tokens</p>
              <p className="mt-0.5 font-mono text-lg font-bold text-ink">{fmt(t.input_tokens)}</p>
            </div>
            <div>
              <p className="text-[11px] font-semibold text-ink-muted">Calls</p>
              <p className="mt-0.5 font-mono text-lg font-bold text-ink">{t.calls.toLocaleString("en-IN")}</p>
            </div>
            <div>
              <p className="text-[11px] font-semibold text-ink-muted">Est. cost</p>
              <p className="mt-0.5 font-mono text-lg font-bold text-ink">
                {fmtCost(t.estimated_cost)}{t.has_unrated && <span className="ml-1 text-sm font-semibold text-warning" title="Some embedding models have no cost rate yet">*</span>}
              </p>
              <p className="text-[11px] text-ink-muted"><TrendBadge pct={t.trend_pct} /> vs prior</p>
            </div>
          </div>
          <div className="divide-y divide-border-subtle">
            {emb.by_purpose.map(f => {
              const pct = maxUse > 0 ? Math.max(3, Math.round((f.input_tokens / maxUse) * 100)) : 0;
              return (
                <div key={f.purpose} className="grid grid-cols-[minmax(0,190px)_1fr_64px] items-center gap-3 py-1.5">
                  <span className="truncate text-sm font-medium text-ink">{EMBED_PURPOSE_LABELS[f.purpose] || f.purpose}</span>
                  <div className="h-2.5 rounded bg-surface-mid"><div className="h-full rounded bg-primary/60" style={{ width: `${pct}%` }} /></div>
                  <span className="text-right font-mono text-xs text-ink-secondary">{fmt(f.input_tokens)}</span>
                </div>
              );
            })}
            <p className="pt-2 text-[11px] text-ink-muted">
              {emb.by_provider.map(p => `${PROVIDER_LABELS[p.provider] || p.provider} ${fmt(p.input_tokens)}`).join(" · ")}
            </p>
          </div>
        </div>
      ) : (
        <p className="py-4 text-center text-sm text-ink-muted">No embedding calls in this window.</p>
      )}
    </div>
  );
}
