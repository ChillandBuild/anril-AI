"use client";
import Link from "next/link";
import useSWR from "swr";
import { AlertTriangle, CheckCircle2, RefreshCw } from "lucide-react";
import { operatorFetch, relTime } from "@/lib/operator";
import { attentionHref, type AttentionItem, type AttentionResponse } from "@/lib/operatorAttention";
import { SmsCreditRequestsCard } from "../components/sms-credit-requests-card";

const SEVERITY_STYLE: Record<AttentionItem["severity"], { label: string; cls: string }> = {
  critical: { label: "Critical", cls: "bg-danger/10 text-danger" },
  warning: { label: "Warning", cls: "bg-warning/10 text-warning" },
  info: { label: "Info", cls: "bg-surface-muted text-ink-secondary" },
  request: { label: "Request", cls: "bg-primary-light text-primary" },
};

export default function NeedsAttentionPage() {
  const { data, error, isLoading, mutate } = useSWR<AttentionResponse>(
    "operator:attention",
    () => operatorFetch<AttentionResponse>("/api/v1/operator/attention"),
    { refreshInterval: 60_000 },
  );

  const counts = data?.counts;
  const cards = counts
    ? [
        { label: "Critical alerts", value: counts.alerts_critical },
        { label: "Warnings", value: counts.alerts_warning },
        { label: "Subscription requests", value: counts.subscription_requests },
        { label: "Password, SMS and setup help", value: counts.password_help + counts.sms_credits + counts.setup_help },
      ]
    : [];

  return (
    <div className="mx-auto max-w-5xl px-6 py-6">
      <div className="mb-5 flex items-center justify-end">
        <button
          onClick={() => void mutate()}
          className="flex h-8 items-center gap-1.5 rounded-lg border border-border bg-white px-2.5 text-xs font-semibold text-ink-secondary transition-colors hover:bg-surface-mid hover:text-ink"
        >
          <RefreshCw size={13} aria-hidden /> Refresh
        </button>
      </div>

      {error && !data && <p role="alert" className="text-sm text-danger">Couldn&apos;t load this page. Try Refresh.</p>}
      {isLoading && !data && <p className="text-sm text-ink-muted">Loading…</p>}

      {data && (
        <>
          <div className="mb-6 grid grid-cols-2 gap-4 md:grid-cols-4">
            {cards.map((c) => (
              <div key={c.label} className="rounded-card border border-border bg-white p-4 shadow-sm">
                <div className="text-2xl font-bold text-ink">{c.value}</div>
                <div className="mt-1 text-xs text-ink-muted">{c.label}</div>
              </div>
            ))}
          </div>

          {data.items.length === 0 ? (
            <div className="flex items-center gap-2 rounded-card border border-border bg-white p-6 text-sm text-ink-secondary shadow-sm">
              <CheckCircle2 size={18} className="text-success" /> Nothing is waiting on you.
            </div>
          ) : (
            <ul className="divide-y divide-border rounded-card border border-border bg-white shadow-sm">
              {data.items.map((item, i) => {
                const style = SEVERITY_STYLE[item.severity] ?? SEVERITY_STYLE.info;
                const href = attentionHref(item);
                return (
                  <li key={`${item.kind}-${i}`} className="flex items-center gap-3 px-4 py-3">
                    {item.severity === "critical" && <AlertTriangle size={16} className="shrink-0 text-danger" />}
                    <span className={`shrink-0 rounded-full px-2.5 py-0.5 text-xs font-semibold ${style.cls}`}>{style.label}</span>
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-sm font-semibold text-ink">
                        {item.title}{item.tenant_name ? ` · ${item.tenant_name}` : ""}
                      </p>
                      <p className="truncate text-xs text-ink-muted">
                        {item.detail}{item.created_at ? ` · waiting ${relTime(item.created_at)}` : ""}
                      </p>
                    </div>
                    <Link href={href} className="inline-flex h-7 shrink-0 items-center rounded-md border border-border bg-white px-2.5 text-[11.5px] font-semibold text-primary transition-colors hover:border-primary/40 hover:bg-primary-light">Open</Link>
                  </li>
                );
              })}
            </ul>
          )}
        </>
      )}

      {/* SMS credit asks are acted on here (they used to sit on the Clients page). */}
      <div className="mt-6">
        <SmsCreditRequestsCard />
      </div>
    </div>
  );
}
