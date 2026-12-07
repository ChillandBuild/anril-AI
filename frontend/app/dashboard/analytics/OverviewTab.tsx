"use client";

import Link from "next/link";
import { ArrowRight, X } from "lucide-react";
import { useEffect, useState } from "react";
import useSWR from "swr";
import type { RangeValue } from "@/components/analytics/RangePicker";
import type { ComparisonSelection } from "@/components/analytics/periodSelection";
import { formatRupees, getAskPins, monthLabel, saveAskPins, type OverviewReport, type SalesTarget } from "@/lib/reportsApi";
import { useAuthRole } from "@/app/dashboard/contexts/AuthRoleContext";
import { propertiesApi } from "@/lib/propertiesApi";
import { newChatsGrowth } from "./newChatsGrowth";
import { CompareTab } from "./CompareTab";
import { orderOverviewCards } from "./overviewCardOrder";
import { highlightText } from "./overviewPresentation";
import { ReportFrame } from "./ReportFrame";
import { Metric, MetricGrid, SectionCard } from "./reportsUi";

export function TargetBar({ target }: { target?: SalesTarget | null }) {
  const t = target?.this_month;
  const profit = target?.profit_this_month;
  const hasTarget = !!t && !!t.target_paise;
  const hasProfit = profit?.profit_paise !== undefined && profit?.profit_paise !== null;
  if (!hasTarget && !hasProfit) return null;
  const pct = Math.max(0, Math.round(t?.pct ?? 0));
  const money = t?.money_in_paise !== null && t?.money_in_paise !== undefined;
  const month = t?.month ?? profit?.month;
  return (
    <SectionCard title={`${hasProfit ? "Target & profit" : "Target"} for ${month ? monthLabel(month) : "this month"}`}>
      {hasTarget && (
        <>
          <p className="font-body text-sm text-on-surface">
            {money ? `${formatRupees(t?.money_in_paise)} of ${formatRupees(t?.target_paise)} · ` : ""}
            <span className="font-bold">{pct}%</span>
            {!money ? " of the target" : ""}
          </p>
          <div className="mt-3 h-3 overflow-hidden rounded-full bg-surface-mid" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.min(pct, 100)} aria-label="Target progress">
            <div className="h-full rounded-full bg-primary" style={{ width: `${Math.min(pct, 100)}%` }} />
          </div>
        </>
      )}
      {hasProfit && (
        <p className={`font-body text-sm text-on-surface${hasTarget ? " mt-3" : ""}`}>
          Estimated profit so far: <span className="font-bold">{formatRupees(profit?.profit_paise)}</span>
          <span className="text-[#556274]"> (sales less refunds, cost of items sold and expenses)</span>
        </p>
      )}
    </SectionCard>
  );
}

export function OverviewTab({
  query, range, comparison, onMoneyHidden,
}: {
  query: string | null;
  range: RangeValue;
  comparison: ComparisonSelection;
  onMoneyHidden: (hidden: boolean) => void;
}) {
  // The business type only re-orders the cards. Someone who cannot read it, or a failed read, keeps today's order.
  const { role, permissions } = useAuthRole();
  const canReadType = role === "owner" || permissions.includes("catalog.view") || permissions.includes("catalog.manage");
  const { data: business } = useSWR(canReadType ? "properties/availability" : null, propertiesApi.availability, {
    revalidateOnFocus: false,
    shouldRetryOnError: false,
  });
  // Both reports start loading together; one loader covers them until both are ready.
  const [compareReady, setCompareReady] = useState(false);
  const canPin = role === "owner" || permissions.includes("settings.manage");
  const [pins, setPins] = useState<string[]>([]);
  useEffect(() => {
    getAskPins().then(setPins).catch(() => setPins([]));
  }, []);
  const unpin = (q: string) => saveAskPins(pins.filter((p) => p !== q)).then(setPins).catch(() => undefined);
  return (
    <div className="space-y-6">
      <ReportFrame<OverviewReport> tab="overview" query={query} csvTab="overview" onMoneyHidden={onMoneyHidden} extraLoading={!compareReady}>
        {(data, tools) => (
          <div className="space-y-5">
            {data.unmarked_chats && data.unmarked_chats.count > 0 && (
              <Link
                href={data.unmarked_chats.href}
                className="inline-flex items-center gap-2 rounded-full bg-amber-50 px-4 py-2 font-label text-sm font-bold text-amber-900 ring-1 ring-amber-200 hover:bg-amber-100"
              >
                {data.unmarked_chats.count.toLocaleString("en-IN")} chats not marked yet <ArrowRight size={14} />
              </Link>
            )}
            <TargetBar target={data.target} />
            {data.todo?.length > 0 && (
              <SectionCard title="3 things to do this week">
                <ul className="space-y-2">
                  {data.todo.slice(0, 3).map((item) => (
                    <li key={item.href + item.text}>
                      <Link href={item.href} className="flex items-center justify-between gap-3 rounded-xl px-3 py-3 ring-1 ring-surface-mid hover:bg-surface-low">
                        <span className="font-body text-sm text-on-surface">{item.text}</span>
                        <ArrowRight size={14} className="shrink-0 text-[#556274]" aria-hidden="true" />
                      </Link>
                    </li>
                  ))}
                </ul>
              </SectionCard>
            )}
            {data.cards?.length > 0 && (
              <MetricGrid>
                {orderOverviewCards(data.cards, business?.business_type).slice(0, 7).map((c) => {
                  // Over 30 days the New chats tile says its period and change in one line, instead of a bare arrow.
                  const says30d = c.key === "first_chats" ? newChatsGrowth(range.preset, comparison.mode, c.value, c.before, !!data.before) : null;
                  return (
                    <Metric
                      key={c.key}
                      statKey={c.key}
                      label={c.label}
                      value={c.value}
                      before={says30d ? undefined : data.before ? c.before ?? null : undefined}
                      kind={c.kind}
                      people={c.people ?? null}
                      href={c.href}
                      hint={says30d ? says30d.text : c.estimate ? "An estimate" : undefined}
                      hintTone={says30d?.tone ?? null}
                      onPeople={tools.openPeople}
                    />
                  );
                })}
              </MetricGrid>
            )}
            {pins.length > 0 && (
              <section aria-label="Pinned questions" className="min-w-0">
                <h2 className="mb-2 font-display text-sm font-bold text-primary">Pinned questions</h2>
                <div className="flex flex-wrap gap-2">
                  {pins.map((q) => (
                    <span key={q} className="inline-flex max-w-full items-center rounded-full bg-surface-low ring-1 ring-surface-mid">
                      <Link href={`/dashboard/analytics?tab=ask&q=${encodeURIComponent(q)}`} className="min-w-0 truncate px-3 py-1.5 font-label text-xs text-on-surface hover:text-primary">
                        {q}
                      </Link>
                      {canPin && (
                        <button type="button" onClick={() => void unpin(q)} aria-label={`Unpin: ${q}`} className="shrink-0 rounded-full p-1.5 text-[#556274] hover:text-red-700">
                          <X size={12} />
                        </button>
                      )}
                    </span>
                  ))}
                </div>
              </section>
            )}
            {data.highlights && data.highlights.length > 0 && (
              <section aria-label="Highlights" className="min-w-0">
                <h2 className="mb-2 font-display text-sm font-bold text-primary">Highlights</h2>
                <div className="grid grid-cols-2 gap-2 lg:grid-cols-4">
                  {data.highlights.map((h) => {
                    const t = highlightText(h);
                    return (
                      <Link key={h.key} href={h.href} className="min-w-0 rounded-xl bg-surface p-3 shadow-card ring-1 ring-[#c4c7c7]/15 hover:bg-surface-low">
                        <span className="block truncate font-label text-xs text-[#556274]">{t.title}</span>
                        <span className="mt-1 block break-words font-display text-base font-bold text-primary">{t.value}</span>
                        {t.sub && <span className="block truncate font-label text-xs text-[#556274]">{t.sub}</span>}
                      </Link>
                    );
                  })}
                </div>
              </section>
            )}
          </div>
        )}
      </ReportFrame>
      <div className={compareReady ? undefined : "hidden"}>
        <CompareTab range={range} comparison={comparison} onLoaded={setCompareReady} hideLoader />
      </div>
    </div>
  );
}
