/** Pure wording for the Results screen: the "vs before" labels and the green "In short" sentence. */
import { formatRupees } from "@/lib/reportsApi";
import type { ResultsPeriod, ResultsPerson, ResultsRow } from "@/lib/callIqApi";

/** Fewer calls than this and a connect rate says nothing about a person. */
export const MIN_CALLS_FOR_RATE = 5;

const BEFORE: Record<ResultsPeriod, string> = {
  today: "yesterday by this time",
  "7d": "the 7 days before",
  "30d": "the 30 days before",
  month: "last month",
};

/** "+12% vs last month", "+4 vs yesterday by this time" (nothing before to take a percent of), "Same as ...", "−3% vs ...". */
export function changeLabel(now: number, prev: number, period: ResultsPeriod): string {
  const before = BEFORE[period];
  if (now === prev) return `Same as ${before}`;
  if (prev <= 0) return `+${now} vs ${before}`;
  const pct = Math.round(((now - prev) / prev) * 100);
  if (pct === 0) return `${now > prev ? "+" : "−"}${Math.abs(now - prev)} vs ${before}`;
  return `${pct > 0 ? "+" : "−"}${Math.abs(pct)}% vs ${before}`;
}

/** The "Callbacks late" card: "2 of 5", "None due", or "Couldn't load" when the lookup failed (null). */
export function callbacksValue(callbacks: { late: number; total: number } | null): string {
  if (callbacks === null) return "Couldn't load";
  return callbacks.total ? `${callbacks.late} of ${callbacks.total}` : "None due";
}

/** Share of calls that were picked up, whole percent, or null with no calls. */
export function connectPct(row: Pick<ResultsRow, "calls" | "connected">): number | null {
  return row.calls > 0 ? Math.round((row.connected / row.calls) * 100) : null;
}

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/**
 * One plain sentence about the days, from the numbers. Parts with nothing to say are left out;
 * money only when the person may see it. Null when nothing happened (no card is shown).
 */
export function inShort(
  totals: ResultsRow,
  people: ResultsPerson[],
  sees_money: boolean,
  callbacks?: { late: number; total: number } | null,
): string | null {
  if (totals.calls <= 0) return null;
  const parts: string[] = [];

  if (sees_money && (totals.revenue_paise ?? 0) > 0) {
    parts.push(`${formatRupees(totals.revenue_paise)} in sales from ${plural(totals.orders, "order", "orders")}.`);
  }

  const bestVisits = people
    .filter((p) => (p.visits ?? 0) > 0)
    .sort((a, b) => (b.visits ?? 0) - (a.visits ?? 0) || b.calls - a.calls || a.name.localeCompare(b.name))[0];
  if (bestVisits) parts.push(`${bestVisits.name} booked the most visits (${bestVisits.visits}).`);

  // A "lowest" only means something when there is someone to compare with.
  const rated = people.filter((p) => p.calls >= MIN_CALLS_FOR_RATE);
  if (rated.length >= 2) {
    const lowest = rated.sort((a, b) => (connectPct(a) ?? 0) - (connectPct(b) ?? 0) || a.name.localeCompare(b.name))[0];
    parts.push(`${lowest.name} has the lowest connect rate (${connectPct(lowest)}%).`);
  }

  if (callbacks && callbacks.late > 0) {
    parts.push(`${plural(callbacks.late, "scheduled call was", "scheduled calls were")} late.`);
  }

  return parts.length ? parts.join(" ") : null;
}
