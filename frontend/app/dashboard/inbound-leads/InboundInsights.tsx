"use client";
import useSWR from "swr";
import { api, type InboundLeadFilters } from "@/lib/api";
import { cn } from "@/lib/utils";

export type InboundTab = "all" | "wants" | "lost";

export const INBOUND_TABS: { value: InboundTab; label: string }[] = [
  { value: "all", label: "All leads" },
  { value: "wants", label: "What they want" },
  { value: "lost", label: "Why lost" },
];

/** All leads / What they want / Why lost, under the filters. */
export function InboundTabs({ tab, onChange }: { tab: InboundTab; onChange: (t: InboundTab) => void }) {
  return (
    <div role="tablist" aria-label="Inbound leads view" className="flex gap-1 border-b border-[#e2e8f0]">
      {INBOUND_TABS.map((t) => (
        <button
          key={t.value}
          type="button"
          role="tab"
          aria-selected={tab === t.value}
          onClick={() => onChange(t.value)}
          className={cn(
            "-mb-px border-b-2 px-4 py-2.5 text-sm font-semibold transition-colors",
            tab === t.value ? "border-primary text-primary" : "border-transparent text-[#475467] hover:text-[#0A1528]",
          )}
        >
          {t.label}
        </button>
      ))}
    </div>
  );
}

/**
 * What they want (grouped, with how many are Hot) or Why lost (grouped reasons), for the leads the
 * filters on screen match. Tapping a row searches the list for it.
 */
export function InsightsList({ tab, filters, onPick }: { tab: "wants" | "lost"; filters: InboundLeadFilters; onPick: (text: string) => void }) {
  const key = JSON.stringify(filters);
  const { data, error } = useSWR(["inbound-insights", key], () => api.inboundLeads.insights(filters));
  const rows: { text: string; count: number; hot?: number }[] = tab === "wants" ? data?.wants ?? [] : data?.lost ?? [];
  const most = Math.max(1, ...rows.map((r) => r.count));
  return (
    <div className="overflow-hidden rounded-2xl border border-[#e2e8f0] bg-white shadow-sm">
      <div className="flex items-baseline justify-between gap-3 border-b border-[#f1f5f9] px-5 py-3">
        <h3 className="text-sm font-bold text-[#0A1528]">{tab === "wants" ? "What people asked for" : "Why people didn't buy"}</h3>
        {data && (
          <span className="text-xs text-[#64748b]">
            {tab === "wants"
              ? `${data.with_wants.toLocaleString("en-IN")} leads said what they want`
              : `${data.lost_total.toLocaleString("en-IN")} marked Lost`}
          </span>
        )}
      </div>
      {error ? (
        <p className="px-5 py-8 text-center text-sm text-[#64748b]">Couldn&apos;t load this. Try again in a moment.</p>
      ) : !data ? (
        <div className="space-y-2 p-5">{[0, 1, 2].map((i) => <div key={i} className="h-6 animate-pulse rounded bg-slate-100" />)}</div>
      ) : rows.length === 0 ? (
        <p className="px-5 py-8 text-center text-sm text-[#64748b]">
          {tab === "wants"
            ? "Nothing yet. Anril AI saves what each person wants as they chat."
            : "Nobody marked Lost in this view."}
        </p>
      ) : (
        <ul className="divide-y divide-[#f1f5f9]">
          {rows.map((r) => (
            <li key={r.text}>
              <button
                type="button"
                onClick={() => onPick(r.text)}
                title={tab === "wants" ? `Show the leads who want ${r.text}` : undefined}
                disabled={tab === "lost"}
                className="grid w-full grid-cols-[minmax(0,14rem)_1fr_auto] items-center gap-4 px-5 py-2.5 text-left hover:bg-[#f8fafc] disabled:cursor-default disabled:hover:bg-transparent"
              >
                <span className="truncate text-sm font-semibold capitalize text-[#0A1528]">{r.text}</span>
                <span className="h-2 overflow-hidden rounded-full bg-slate-100" aria-hidden="true">
                  <span className={cn("block h-full rounded-full", tab === "wants" ? "bg-primary/70" : "bg-[#98a2b3]")}
                    style={{ width: `${(r.count / most) * 100}%` }} />
                </span>
                <span className="whitespace-nowrap text-right text-sm tabular-nums text-[#0A1528]">
                  <span className="font-bold">{r.count}</span>
                  {(r.hot ?? 0) > 0 && <span className="ml-1.5 text-xs font-semibold text-[#b42318]">🔥 {r.hot}</span>}
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
