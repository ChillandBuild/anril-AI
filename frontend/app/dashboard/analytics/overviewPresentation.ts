import type { CompareMoney, CompareResponseTimes } from "@/lib/api";
import { formatRupees, type OverviewHighlight } from "@/lib/reportsApi";

type Summary = Record<string, number>;

type OverviewPeriod = {
  summary: Summary;
  money: CompareMoney;
  response: CompareResponseTimes;
  daily_segment_mix?: {
    day: string;
    hot: number;
    warm: number;
    cold: number;
    disqualified: number;
  }[];
};

type PreviousOverviewPeriod = Pick<OverviewPeriod, "summary" | "money" | "response">;

export type FunnelStep = {
  label: string;
  count: number;
};

export type LeadTrendPoint = {
  day: string;
  count: number;
};

export type PerformanceCard = {
  label: string;
  value: string;
  delta: number | null;
  scope: "Selected period";
  lowerIsBetter?: boolean;
  tone?: string;
};

function count(summary: Summary, key: string): number {
  return Number(summary[key] ?? 0);
}

function percentageDelta(current: number | null, previous: number | null): number | null {
  if (current == null || previous == null || previous === 0) return null;
  return Math.round(((current - previous) / previous) * 100);
}

function formatMoney(value: number | null): string {
  return value == null ? "—" : `₹${Math.round(value).toLocaleString("en-IN")}`;
}

function formatSeconds(value: number | null): string {
  if (value == null) return "—";
  if (value < 60) return `${Math.round(value)}s`;
  return `${Math.round(value / 60)}m`;
}

export function buildPerformanceCard({
  current,
  previous,
}: {
  current: number | null;
  previous: number | null;
}) {
  return {
    current,
    previous,
    delta: percentageDelta(current, previous),
    scope: "Selected period" as const,
  };
}

export function buildFunnel(summary: Summary): FunnelStep[] {
  const newLeads = count(summary, "new_leads");
  return [
    { label: "New", count: newLeads },
    { label: "Became Hot", count: count(summary, "hot") },
    { label: "Became customers", count: count(summary, "converted") },
  ];
}

export function buildOverviewCards({
  current,
  previous,
}: {
  current: OverviewPeriod;
  previous: PreviousOverviewPeriod | null;
}): PerformanceCard[] {
  const currentSummary = current.summary;
  const previousSummary = previous?.summary ?? null;
  const newLeads = count(currentSummary, "new_leads");
  const converted = count(currentSummary, "converted");
  const costPerLead = current.money.cost_per_lead ?? null;
  const replyTime = current.response.p50_seconds ?? null;

  return [
    {
      label: "New leads",
      value: newLeads.toLocaleString(),
      tone: "border-t-sky-400",
      ...buildPerformanceCard({
        current: newLeads,
        previous: previousSummary ? count(previousSummary, "new_leads") : null,
      }),
    },
    {
      label: "Conversions",
      value: converted.toLocaleString(),
      tone: "border-t-emerald-400",
      ...buildPerformanceCard({
        current: converted,
        previous: previousSummary ? count(previousSummary, "converted") : null,
      }),
    },
    {
      label: "Cost per lead",
      value: formatMoney(costPerLead),
      lowerIsBetter: true,
      tone: "border-t-amber-400",
      ...buildPerformanceCard({
        current: costPerLead,
        previous: previous?.money.cost_per_lead ?? null,
      }),
    },
    {
      label: "Usual reply time",
      value: formatSeconds(replyTime),
      lowerIsBetter: true,
      tone: "border-t-purple-400",
      ...buildPerformanceCard({
        current: replyTime,
        previous: previous?.response.p50_seconds ?? null,
      }),
    },
  ];
}

export function buildTrend(current: OverviewPeriod): LeadTrendPoint[] {
  return (current.daily_segment_mix ?? []).map((point) => ({
    day: point.day,
    count: point.hot + point.warm + point.cold + point.disqualified,
  }));
}

/** The words on one "Right now" tile. Rupees appear only when the server sent them. */
export function highlightText(h: OverviewHighlight): { title: string; value: string; sub?: string } {
  if (h.key === "money_back") {
    const v = typeof h.value === "number" ? h.value : null;
    return { title: h.label, value: v === null ? "—" : `₹${v.toFixed(2)} back per ₹1` };
  }
  if (h.key === "top_seller") {
    const bits: string[] = [];
    if (typeof h.qty === "number") bits.push(`${h.qty.toLocaleString("en-IN")} sold`);
    if (typeof h.sales_paise === "number") bits.push(formatRupees(h.sales_paise));
    return { title: h.label, value: String(h.value ?? "—"), sub: bits.length ? bits.join(" · ") : undefined };
  }
  const value = typeof h.value === "number" ? h.value.toLocaleString("en-IN") : String(h.value ?? "—");
  const sub = typeof h.to_collect_paise === "number" && h.to_collect_paise > 0 ? `${formatRupees(h.to_collect_paise)} to collect` : undefined;
  return { title: h.label, value, sub };
}
