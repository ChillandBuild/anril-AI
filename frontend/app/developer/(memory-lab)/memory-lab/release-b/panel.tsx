"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { createClient } from "@/lib/supabase/client";
import type { ClientChoice } from "@/lib/memory-lab/live";
import { ist } from "@/lib/memory-lab/time";
import {
  DIAGNOSTIC_ENGINES,
  DIAGNOSTIC_SOURCES,
  DIAGNOSTIC_STAGES,
  DIAGNOSTIC_STAGE_LABEL,
  FAILURE_CATEGORIES,
  FAILURE_CATEGORY_LABEL,
  getLedgerStatusBadge,
  getSourceBadge,
  getVerdictBadge,
  parseBlindBatchItem,
  parseDiagnosticEnvelope,
  parseReleaseBSummary,
  type BadgeTone,
  type BlindBatchItem,
  type DiagnosticEngine,
  type DiagnosticItemEnvelope,
  type DiagnosticSource,
  type ReleaseBSummaryResponse,
  type StageVerdictValue,
} from "@/lib/memory-lab/release-b";

const API_ERROR_TEXT: Record<number, string> = {
  401: "Your developer session expired. Sign in again.",
  403: "You are not authorised for this client or review item.",
  404: "Memory Lab v2 is unavailable or disabled for this client.",
  409: "Version conflict: this record changed or already exists with a different digest.",
  422: "The request was rejected by metadata-only validation.",
  502: "The server response failed strict metadata-only validation.",
  503: "The Memory Lab v2 service is unavailable.",
  504: "The Memory Lab v2 request timed out.",
};

const TONE_CLASS: Record<BadgeTone, string> = {
  neutral: "border-slate-200 bg-slate-100 text-slate-700",
  success: "border-teal-200 bg-teal-50 text-teal-800",
  danger: "border-rose-200 bg-rose-50 text-rose-800",
  warning: "border-amber-200 bg-amber-50 text-amber-800",
  info: "border-sky-200 bg-sky-50 text-sky-800",
};

const BTN =
  "rounded-lg border border-border bg-white px-3 py-2 text-sm font-medium text-ink transition hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50";

function resolveApiOrigin(): string | null {
  const raw = process.env.NEXT_PUBLIC_API_URL || "";
  if (!raw) return null;
  try {
    const parsed = new URL(raw);
    const isLoopback =
      parsed.protocol === "http:" && ["localhost", "127.0.0.1", "[::1]"].includes(parsed.hostname);
    if ((!isLoopback && parsed.protocol !== "https:") || parsed.username || parsed.password) {
      return null;
    }
    return parsed.origin;
  } catch {
    return null;
  }
}

function formatUsd(amount: number | null | undefined): string {
  if (amount == null || !Number.isFinite(amount)) return "Not recorded";
  if (amount === 0) return "$0.0000";
  return amount < 0.01 ? `$${amount.toFixed(6)}` : `$${amount.toFixed(4)}`;
}

function Badge({ tone, children }: { tone: BadgeTone; children: React.ReactNode }) {
  return (
    <span
      className={`inline-flex items-center rounded-full border px-2 py-0.5 text-xs font-medium ${TONE_CLASS[tone]}`}
    >
      {children}
    </span>
  );
}

async function getDeveloperBearer(): Promise<string | null> {
  const supabase = createClient();
  const {
    data: { session },
  } = await supabase.auth.getSession();
  return session?.access_token ?? null;
}

export function ReleaseBPanel({
  clients,
  mode,
}: {
  clients: ClientChoice[];
  mode: "developer" | "offline";
}) {
  const [selectedTenant, setSelectedTenant] = useState("");
  const [sourceFilter, setSourceFilter] = useState<DiagnosticSource | "">("");
  const [engineFilter, setEngineFilter] = useState<DiagnosticEngine | "">("");
  const [limit, setLimit] = useState("50");
  const activeTenant = clients.find((c) => c.id === selectedTenant);

  return (
    <section className="mx-auto w-full max-w-6xl space-y-6 p-4 text-ink md:p-8">
      <header className="space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="font-heading text-2xl font-semibold sm:text-3xl">Memory Lab v2</h1>
          <Badge tone="info">Metadata-only</Badge>
          <Badge tone="neutral">Internal reference only</Badge>
        </div>
        <p className="max-w-3xl text-sm text-ink-secondary">
          Release B diagnostics, 9-category failure attribution, blind batch reviews, and
          billing-deduped internal reference cost. Operation status (API 200) never implies answer
          correctness; verdicts come strictly from independent evaluation. No customer invoices,
          secrets, or raw message text are ever shown here.
        </p>
      </header>

      {mode === "offline" ? (
        <div className="rounded-xl border border-border bg-white p-5 text-sm text-ink-secondary">
          <p className="font-medium text-ink">Offline mode active</p>
          <p className="mt-1">
            No live developer backend is connected. Simulated data is intentionally never shown as
            live traffic. Sign in with a developer session when Memory Lab live mode is enabled to
            inspect diagnostics.
          </p>
        </div>
      ) : clients.length === 0 ? (
        <div className="rounded-xl border border-border bg-white p-5 text-sm text-ink-secondary">
          No Release B clients are configured for your developer account.
        </div>
      ) : (
        <>
          <div className="grid grid-cols-1 gap-3 rounded-xl border border-border bg-white p-4 sm:grid-cols-2 lg:grid-cols-4">
            <label className="block min-w-0 text-xs font-medium text-ink-secondary">
              Client
              <select
                className="mt-1 block w-full rounded-lg border border-border bg-white px-2.5 py-2 text-sm text-ink"
                value={selectedTenant}
                onChange={(e) => setSelectedTenant(e.target.value)}
              >
                <option value="">Select a client</option>
                {clients.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.label}
                  </option>
                ))}
              </select>
            </label>
            <label className="block min-w-0 text-xs font-medium text-ink-secondary">
              Traffic source
              <select
                className="mt-1 block w-full rounded-lg border border-border bg-white px-2.5 py-2 text-sm text-ink"
                value={sourceFilter}
                onChange={(e) => setSourceFilter(e.target.value as DiagnosticSource | "")}
              >
                <option value="">All sources (separated)</option>
                {DIAGNOSTIC_SOURCES.map((src) => (
                  <option key={src} value={src}>
                    {getSourceBadge(src).label}
                  </option>
                ))}
              </select>
            </label>
            <label className="block min-w-0 text-xs font-medium text-ink-secondary">
              Actual engine
              <select
                className="mt-1 block w-full rounded-lg border border-border bg-white px-2.5 py-2 text-sm text-ink"
                value={engineFilter}
                onChange={(e) => setEngineFilter(e.target.value as DiagnosticEngine | "")}
              >
                <option value="">All engines</option>
                {DIAGNOSTIC_ENGINES.map((eng) => (
                  <option key={eng} value={eng}>
                    {eng}
                  </option>
                ))}
              </select>
            </label>
            <label className="block min-w-0 text-xs font-medium text-ink-secondary">
              Row limit
              <select
                className="mt-1 block w-full rounded-lg border border-border bg-white px-2.5 py-2 text-sm text-ink"
                value={limit}
                onChange={(e) => setLimit(e.target.value)}
              >
                <option value="25">25</option>
                <option value="50">50</option>
                <option value="100">100</option>
                <option value="200">200</option>
              </select>
            </label>
          </div>

          {activeTenant && (
            <TenantReleaseBWorkspace
              key={`${activeTenant.id}:${sourceFilter}:${engineFilter}:${limit}`}
              tenantId={activeTenant.id}
              sourceFilter={sourceFilter}
              engineFilter={engineFilter}
              limit={limit}
            />
          )}
        </>
      )}
    </section>
  );
}

function TenantReleaseBWorkspace({
  tenantId,
  sourceFilter,
  engineFilter,
  limit,
}: {
  tenantId: string;
  sourceFilter: DiagnosticSource | "";
  engineFilter: DiagnosticEngine | "";
  limit: string;
}) {
  const abortRef = useRef<AbortController | null>(null);
  const [tab, setTab] = useState<"diagnostics" | "blind">("diagnostics");
  const [items, setItems] = useState<DiagnosticItemEnvelope[]>([]);
  const [summary, setSummary] = useState<ReleaseBSummaryResponse | null>(null);
  const [blindItems, setBlindItems] = useState<BlindBatchItem[]>([]);
  const [status, setStatus] = useState<"idle" | "loading" | "ready" | "failed">("idle");
  const [error, setError] = useState("");
  const [actionMsg, setActionMsg] = useState("");
  const [busyKey, setBusyKey] = useState<string | null>(null);

  useEffect(() => () => abortRef.current?.abort(), []);

  const loadAll = useCallback(async () => {
    const origin = resolveApiOrigin();
    if (!origin) {
      setError("NEXT_PUBLIC_API_URL is missing or invalid.");
      setStatus("failed");
      return;
    }
    const token = await getDeveloperBearer();
    if (!token) {
      setError(API_ERROR_TEXT[401]);
      setStatus("failed");
      return;
    }
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setStatus("loading");
    setError("");
    setActionMsg("");

    const diagQuery = new URLSearchParams({ tenant_id: tenantId, limit });
    if (sourceFilter) diagQuery.set("source", sourceFilter);
    if (engineFilter) diagQuery.set("engine", engineFilter);

    const sumQuery = new URLSearchParams({ tenant_id: tenantId });
    if (sourceFilter) sumQuery.set("source", sourceFilter);

    const blindQuery = new URLSearchParams({ tenant_id: tenantId });
    const headers = { Authorization: `Bearer ${token}` };

    try {
      const [diagRes, sumRes, blindRes] = await Promise.all([
        fetch(`${origin}/api/v1/developer/memory-lab/v2/diagnostics?${diagQuery}`, {
          headers,
          cache: "no-store",
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]),
          redirect: "error",
        }),
        fetch(`${origin}/api/v1/developer/memory-lab/v2/summary?${sumQuery}`, {
          headers,
          cache: "no-store",
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]),
          redirect: "error",
        }),
        fetch(`${origin}/api/v1/developer/memory-lab/v2/blind-items?${blindQuery}`, {
          headers,
          cache: "no-store",
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]),
          redirect: "error",
        }),
      ]);

      for (const r of [diagRes, sumRes, blindRes]) {
        if (!r.ok) {
          throw new Error(API_ERROR_TEXT[r.status] ?? API_ERROR_TEXT[503]);
        }
      }

      const [diagJson, sumJson, blindJson] = await Promise.all([
        diagRes.json().catch(() => null),
        sumRes.json().catch(() => null),
        blindRes.json().catch(() => null),
      ]);

      const rawItems = diagJson && Array.isArray(diagJson.items) ? diagJson.items : null;
      const parsedItems = rawItems ? rawItems.map(parseDiagnosticEnvelope) : null;
      const parsedSummary = parseReleaseBSummary(sumJson);
      const rawBlind = blindJson && Array.isArray(blindJson.items) ? blindJson.items : null;
      const parsedBlind = rawBlind ? rawBlind.map(parseBlindBatchItem) : null;

      if (
        !parsedItems ||
        parsedItems.some((x: DiagnosticItemEnvelope | null) => x === null) ||
        !parsedSummary ||
        !parsedBlind ||
        parsedBlind.some((x: BlindBatchItem | null) => x === null)
      ) {
        throw new Error(API_ERROR_TEXT[502]);
      }

      controller.signal.throwIfAborted();
      setItems(parsedItems as DiagnosticItemEnvelope[]);
      setSummary(parsedSummary);
      setBlindItems(parsedBlind as BlindBatchItem[]);
      setStatus("ready");
    } catch (err) {
      if (controller.signal.aborted) return;
      setItems([]);
      setSummary(null);
      setBlindItems([]);
      setError(err instanceof Error && err.message ? err.message : API_ERROR_TEXT[503]);
      setStatus("failed");
    }
  }, [tenantId, sourceFilter, engineFilter, limit]);

  async function deleteTrace(traceId: string) {
    if (!window.confirm(`Delete trace ${traceId} and all linked blind review records?`)) return;
    const origin = resolveApiOrigin();
    const token = await getDeveloperBearer();
    if (!origin || !token) {
      setError(API_ERROR_TEXT[401]);
      return;
    }
    setBusyKey(`del:${traceId}`);
    setActionMsg("");
    try {
      const q = new URLSearchParams({ tenant_id: tenantId });
      const res = await fetch(
        `${origin}/api/v1/developer/memory-lab/v2/traces/${encodeURIComponent(traceId)}?${q}`,
        {
          method: "DELETE",
          headers: { Authorization: `Bearer ${token}` },
          cache: "no-store",
          redirect: "error",
        },
      );
      if (!res.ok) throw new Error(API_ERROR_TEXT[res.status] ?? API_ERROR_TEXT[503]);
      setItems((prev) => prev.filter((item) => item.record.trace_id !== traceId));
      setActionMsg(`Trace ${traceId} deleted from diagnostics and blind reviews.`);
      await loadAll();
    } catch (err) {
      setActionMsg(err instanceof Error ? err.message : API_ERROR_TEXT[503]);
    } finally {
      setBusyKey(null);
    }
  }

  async function submitBlindReview(
    item: BlindBatchItem,
    verdict: Exclude<StageVerdictValue, "not_recorded">,
  ) {
    const origin = resolveApiOrigin();
    const token = await getDeveloperBearer();
    if (!origin || !token) {
      setError(API_ERROR_TEXT[401]);
      return;
    }
    setBusyKey(`rev:${item.blind_id}`);
    setActionMsg("");
    try {
      const res = await fetch(`${origin}/api/v1/developer/memory-lab/v2/reviews`, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${token}`,
          "Content-Type": "application/json",
        },
        cache: "no-store",
        redirect: "error",
        body: JSON.stringify({
          tenant_id: tenantId,
          blind_id: item.blind_id,
          record_version: item.record_version,
          record_digest: item.record_digest,
          final_answer_verdict: verdict,
        }),
      });
      if (!res.ok) throw new Error(API_ERROR_TEXT[res.status] ?? API_ERROR_TEXT[503]);
      setActionMsg(`Saved verdict "${verdict}" for ${item.blind_id}.`);
    } catch (err) {
      setActionMsg(err instanceof Error ? err.message : API_ERROR_TEXT[503]);
    } finally {
      setBusyKey(null);
    }
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center gap-3">
        <button className={BTN} disabled={status === "loading"} onClick={loadAll}>
          {status === "loading" ? "Loading…" : status === "idle" ? "Load diagnostics" : "Refresh"}
        </button>
        <div role="tablist" aria-label="Memory Lab v2 views" className="flex flex-wrap gap-2">
          <button
            role="tab"
            aria-selected={tab === "diagnostics"}
            className={`${BTN} ${tab === "diagnostics" ? "border-primary bg-primary/5 text-primary" : ""}`}
            onClick={() => setTab("diagnostics")}
          >
            Diagnostics ({items.length})
          </button>
          <button
            role="tab"
            aria-selected={tab === "blind"}
            className={`${BTN} ${tab === "blind" ? "border-primary bg-primary/5 text-primary" : ""}`}
            onClick={() => setTab("blind")}
          >
            Blind reviews ({blindItems.length})
          </button>
        </div>
        {status === "ready" && (
          <span role="status" className="text-xs text-ink-secondary">
            Showing {items.length} records for {tenantId}
          </span>
        )}
      </div>

      {status === "failed" && (
        <p role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">
          {error}
        </p>
      )}
      {actionMsg && (
        <p role="status" className="rounded-lg border border-sky-200 bg-sky-50 px-4 py-3 text-sm text-sky-900">
          {actionMsg}
        </p>
      )}

      {summary && (
        <div className="space-y-4">
          {summary.has_simulated_data && (
            <div
              role="note"
              className="rounded-lg border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900"
            >
              <strong>Simulated / replay data present.</strong> Demo and staging replay entries are
              kept strictly separated from live Connected API traffic below and are never presented
              as live production measurements.
            </div>
          )}

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <div className="rounded-xl border border-border bg-white p-4">
              <p className="text-xs text-ink-secondary">Confirmed reference cost</p>
              <p className="mt-1 font-mono text-lg font-semibold">
                {formatUsd(summary.confirmed_cost_usd_reference)}
              </p>
              <p className="mt-1 text-xs text-ink-secondary">Settled · Not customer billing</p>
            </div>
            <div className="rounded-xl border border-border bg-white p-4">
              <p className="text-xs text-ink-secondary">Reserved / uncertain cost</p>
              <p className="mt-1 font-mono text-lg font-semibold">
                {formatUsd(summary.reserved_or_uncertain_cost_usd_reference)}
              </p>
              <p className="mt-1 text-xs text-ink-secondary">Internal reference estimate</p>
            </div>
            <div className="rounded-xl border border-border bg-white p-4">
              <p className="text-xs text-ink-secondary">Billing-deduped operations</p>
              <p className="mt-1 font-mono text-lg font-semibold">{summary.unique_operation_count}</p>
              <p className="mt-1 text-xs text-ink-secondary">
                {summary.replayed_duplicates_removed} duplicate(s) removed
              </p>
            </div>
            <div className="rounded-xl border border-border bg-white p-4">
              <p className="text-xs text-ink-secondary">Independent answer verdicts</p>
              <p className="mt-1 text-sm font-medium">
                Pass {summary.verdict_counts.pass} · Fail {summary.verdict_counts.fail} · N/E{" "}
                {summary.verdict_counts.not_evaluated}
              </p>
              <p className="mt-1 text-xs text-ink-secondary">
                Inconclusive {summary.verdict_counts.inconclusive} · API 200 != pass
              </p>
            </div>
          </div>

          <div className="rounded-xl border border-border bg-white p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-sm font-semibold">9-category failure stage attribution</h2>
              <span className="text-xs text-ink-secondary">Earliest proven failing category</span>
            </div>
            <div className="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
              {FAILURE_CATEGORIES.map((cat) => {
                const count = summary.failure_breakdown[cat] ?? 0;
                return (
                  <div
                    key={cat}
                    className={`flex items-center justify-between rounded-lg border px-3 py-2 text-sm ${
                      count > 0 ? "border-rose-200 bg-rose-50/70" : "border-border bg-slate-50"
                    }`}
                  >
                    <span className="min-w-0 truncate">{FAILURE_CATEGORY_LABEL[cat]}</span>
                    <span className="ml-2 font-mono text-xs font-semibold">{count}</span>
                  </div>
                );
              })}
            </div>
          </div>

          {Object.keys(summary.by_source).length > 0 && (
            <div className="rounded-xl border border-border bg-white p-4">
              <h2 className="text-sm font-semibold">Separated by traffic source</h2>
              <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
                {DIAGNOSTIC_SOURCES.filter((src) => summary.by_source[src]).map((src) => {
                  const bucket = summary.by_source[src]!;
                  const srcBadge = getSourceBadge(src);
                  return (
                    <div key={src} className="rounded-lg border border-border bg-slate-50 p-3 text-xs">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <Badge tone={srcBadge.tone}>{srcBadge.label}</Badge>
                        <span className="font-medium text-ink-secondary">
                          {srcBadge.isSynthetic
                            ? "Simulated"
                            : srcBadge.isLiveTraffic
                              ? "Live traffic"
                              : "Non-live"}
                        </span>
                      </div>
                      <p className="mt-2 font-mono text-sm font-semibold">
                        Confirmed {formatUsd(bucket.confirmed_cost_usd_reference)}
                      </p>
                      <p className="mt-0.5 text-ink-secondary">
                        Reserved/uncertain {formatUsd(bucket.reserved_or_uncertain_cost_usd_reference)}
                      </p>
                      <p className="mt-1 text-ink-secondary">
                        Ops {bucket.unique_operation_count} · Tokens{" "}
                        {bucket.tokens.input}/{bucket.tokens.output}/{bucket.tokens.cached}
                      </p>
                    </div>
                  );
                })}
              </div>
            </div>
          )}
        </div>
      )}

      {tab === "diagnostics" ? (
        status === "ready" && items.length === 0 ? (
          <p className="rounded-xl border border-border bg-white p-5 text-sm text-ink-secondary">
            No diagnostic records found for this filter.
          </p>
        ) : (
          <div className="space-y-4">
            {items.map((item) => (
              <DiagnosticCard
                key={`${item.record.trace_id}:${item.record.turn_id}:${item.record.record_version}`}
                item={item}
                deleting={busyKey === `del:${item.record.trace_id}`}
                onDelete={() => deleteTrace(item.record.trace_id)}
              />
            ))}
          </div>
        )
      ) : blindItems.length === 0 ? (
        <p className="rounded-xl border border-border bg-white p-5 text-sm text-ink-secondary">
          No blind review items are assigned to your developer account for this client.
        </p>
      ) : (
        <div className="space-y-3">
          {blindItems.map((item) => {
            const srcBadge = getSourceBadge(item.source);
            const busy = busyKey === `rev:${item.blind_id}`;
            return (
              <article
                key={item.blind_id}
                className="space-y-3 rounded-xl border border-border bg-white p-4 text-sm"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="break-all font-mono text-xs font-semibold">{item.blind_id}</span>
                    <Badge tone={srcBadge.tone}>{srcBadge.label}</Badge>
                    <Badge tone="neutral">v{item.record_version}</Badge>
                  </div>
                  <time className="text-xs text-ink-secondary" dateTime={item.created_at}>
                    {ist(item.created_at)}
                  </time>
                </div>
                <p className="text-xs text-ink-secondary">
                  Masked blind view: engine, model, route, funding source, trace ID, and native
                  stage names are hidden.
                </p>
                <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-3">
                  {DIAGNOSTIC_STAGES.map((stage) => {
                    const sv = item.stage_verdicts[stage];
                    const vb = getVerdictBadge(sv.verdict);
                    return (
                      <div key={stage} className="flex items-center justify-between rounded border border-border bg-slate-50 px-2.5 py-1.5 text-xs">
                        <span className="truncate">{DIAGNOSTIC_STAGE_LABEL[stage]}</span>
                        <Badge tone={vb.tone}>{vb.shortLabel}</Badge>
                      </div>
                    );
                  })}
                </div>
                <div className="flex flex-wrap gap-2">
                  {(["pass", "fail", "inconclusive", "not_evaluated"] as const).map((v) => (
                    <button
                      key={v}
                      className={BTN}
                      disabled={busy}
                      onClick={() => submitBlindReview(item, v)}
                    >
                      Mark {getVerdictBadge(v).label}
                    </button>
                  ))}
                </div>
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
}

function DiagnosticCard({
  item,
  deleting,
  onDelete,
}: {
  item: DiagnosticItemEnvelope;
  deleting: boolean;
  onDelete: () => void;
}) {
  const { record, summary, failure_category: failureCategory, metadata } = item;
  const srcBadge = getSourceBadge(record.source);
  const ansBadge = getVerdictBadge(summary.answer_verdict);
  const ledgerBadge = getLedgerStatusBadge(record.ledger_status);
  const engineSubstituted =
    metadata.requested_engine && metadata.requested_engine !== record.engine;
  const stageLatencies = Object.entries(record.timings_ms);

  return (
    <article className="overflow-hidden rounded-xl border border-border bg-white text-sm">
      <header className="flex flex-wrap items-start justify-between gap-3 bg-slate-50 px-4 py-3">
        <div className="min-w-0 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone={srcBadge.tone}>
              {srcBadge.label}
              {srcBadge.isSynthetic ? " (Simulated)" : srcBadge.isLiveTraffic ? " (Live)" : ""}
            </Badge>
            <Badge tone={ansBadge.tone}>Answer: {ansBadge.label}</Badge>
            <Badge tone={ledgerBadge.tone}>Ledger: {ledgerBadge.label}</Badge>
            <Badge tone={record.operation_completed ? "info" : "warning"}>
              Op {record.operation_completed ? "completed" : "incomplete"}
            </Badge>
            {failureCategory && (
              <Badge tone="danger">{FAILURE_CATEGORY_LABEL[failureCategory]}</Badge>
            )}
          </div>
          <p className="text-xs text-ink-secondary">{summary.explanation}</p>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <time className="text-xs text-ink-secondary" dateTime={record.created_at}>
            {ist(record.created_at)}
          </time>
          <button
            className="rounded-lg border border-rose-200 bg-white px-2.5 py-1 text-xs font-medium text-rose-700 hover:bg-rose-50 disabled:opacity-50"
            disabled={deleting}
            onClick={onDelete}
          >
            {deleting ? "Deleting…" : "Delete trace"}
          </button>
        </div>
      </header>

      <div className="grid grid-cols-1 gap-3 border-t border-border p-4 text-xs sm:grid-cols-2 lg:grid-cols-4">
        <div className="min-w-0 space-y-0.5">
          <p className="font-semibold text-ink">Scope</p>
          <p className="break-all font-mono text-ink-secondary">Tenant: {record.tenant_id}</p>
          <p className="break-all font-mono text-ink-secondary">
            Agent: {record.agent_id ?? "Not recorded"}
          </p>
          <p className="break-all font-mono text-ink-secondary">
            Conv: {record.conversation_id ?? "Not recorded"}
          </p>
          <p className="break-all font-mono text-ink-secondary">
            Trace: {record.trace_id} / {record.turn_id}
          </p>
        </div>

        <div className="min-w-0 space-y-0.5">
          <p className="font-semibold text-ink">Engine, model & config</p>
          <p className="break-all text-ink-secondary">
            Engine: <span className="font-mono">{metadata.requested_engine ?? "n/r"}</span> -&gt;{" "}
            <span className="font-mono font-semibold text-ink">{record.engine}</span>
            {engineSubstituted ? " (substituted)" : ""}
          </p>
          <p className="break-all text-ink-secondary">
            Model: <span className="font-mono">{record.requested_model ?? "n/r"}</span> -&gt;{" "}
            <span className="font-mono font-semibold text-ink">{record.actual_model ?? "n/r"}</span>
            {summary.model_substituted ? " (substituted)" : ""}
          </p>
          <p className="text-ink-secondary">
            Config{" "}
            {record.configuration_version
              ? record.configuration_version.startsWith("v")
                ? record.configuration_version
                : `v${record.configuration_version}`
              : "n/r"}{" "}
            · Preset {metadata.preset_id ?? "n/r"}
          </p>
          <p className="text-ink-secondary">
            Writer {metadata.writer_mode ?? "n/r"} · Timing {metadata.extraction_timing ?? "n/r"} ·
            Queue {metadata.queue_status ?? "not_recorded"}
          </p>
        </div>

        <div className="min-w-0 space-y-0.5">
          <p className="font-semibold text-ink">Route, tokens & cost (internal ref)</p>
          <p className="break-all text-ink-secondary">
            Route: <span className="font-mono">{record.route_id}</span> · Owner:{" "}
            <span className="font-mono">{metadata.credential_owner ?? record.funding_source}</span>
          </p>
          <p className="font-mono text-ink-secondary">
            Tokens in/out/cached: {record.token_usage.input ?? "n/r"} /{" "}
            {record.token_usage.output ?? "n/r"} / {record.token_usage.cached ?? "n/r"}
          </p>
          <p className="font-mono text-ink-secondary">
            {record.ledger_status === "settled" ? "Confirmed" : "Reserved/uncertain"}:{" "}
            {formatUsd(record.cost_usd_reference)}
            {metadata.reserved_cost_usd_reference !== undefined
              ? ` (reserved ${formatUsd(metadata.reserved_cost_usd_reference)})`
              : ""}
          </p>
          <p className="text-ink-secondary">
            Fallback: {record.fallback_reason ?? "none"} ({metadata.fallback_attempts ?? 0} attempts)
          </p>
        </div>

        <div className="min-w-0 space-y-0.5">
          <p className="font-semibold text-ink">Memory & evidence summary</p>
          <p className="font-mono text-ink-secondary">
            ADD {metadata.memory_outcomes?.add ?? 0} · UPD {metadata.memory_outcomes?.update ?? 0} ·
            DEL {metadata.memory_outcomes?.delete ?? 0} · NOOP{" "}
            {metadata.memory_outcomes?.noop ?? 0}
          </p>
          <p className="text-ink-secondary">
            Retrieved evidence:{" "}
            {metadata.retrieved_evidence_count ??
              metadata.retrieved_evidence_ids?.length ??
              "not_recorded"}
          </p>
          {metadata.retrieved_evidence_ids && metadata.retrieved_evidence_ids.length > 0 && (
            <p className="break-all font-mono text-ink-secondary">
              IDs: {metadata.retrieved_evidence_ids.join(", ")}
            </p>
          )}
          <p className="text-ink-secondary">
            Confidence: <span className="font-medium">{summary.confidence}</span>
          </p>
        </div>
      </div>

      <details className="border-t border-border px-4 py-3 text-xs">
        <summary className="cursor-pointer font-medium text-ink">
          Stage verdicts ({DIAGNOSTIC_STAGES.length}) & stage latency ({stageLatencies.length})
        </summary>
        <div className="mt-3 space-y-3">
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {DIAGNOSTIC_STAGES.map((stage) => {
              const sv = record.stage_verdicts[stage];
              const vb = getVerdictBadge(sv.verdict);
              return (
                <div
                  key={stage}
                  className="rounded-lg border border-border bg-slate-50 p-2.5"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-medium">{DIAGNOSTIC_STAGE_LABEL[stage]}</span>
                    <Badge tone={vb.tone}>{vb.shortLabel}</Badge>
                  </div>
                  <p className="mt-1 break-all font-mono text-[11px] text-ink-secondary">
                    native: {sv.native_stage ?? "n/r"} · reason: {sv.reason_code ?? "none"}
                  </p>
                </div>
              );
            })}
          </div>
          {stageLatencies.length > 0 && (
            <div className="flex flex-wrap gap-2">
              {stageLatencies.map(([stageKey, ms]) => (
                <span
                  key={stageKey}
                  className="rounded border border-border bg-slate-50 px-2 py-1 font-mono text-[11px] text-ink-secondary"
                >
                  {stageKey}: {ms == null ? "n/r" : `${ms} ms`}
                </span>
              ))}
            </div>
          )}
        </div>
      </details>
    </article>
  );
}
