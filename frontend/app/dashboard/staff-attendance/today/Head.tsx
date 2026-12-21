import Link from "next/link";
import { cn, formatDate } from "@/lib/utils";
import { Card, Empty } from "../parts";
import { ROOT } from "../tabs";
import type { TodayData } from "./types";

const TONE: Record<string, string> = {
  in: "text-success", late: "text-amber-700", leave: "text-blue-700", absent: "text-danger", flags: "text-danger", forgot: "text-danger",
  long_breaks: "text-amber-700", checks_missed: "text-danger", needs_review: "text-amber-700",
};
const TO_REVIEW = ["flags", "needs_review"];

/** The numbers of the day. A number opens its list: the flagged ones, the surprise checks, or the people below. */
export function Counts({ counts, onReview }: { counts: TodayData["counts"]; onReview: () => void }) {
  return (
    <div>
      <ul className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-6">
        {counts.map(({ key, label, n }) => {
          const tile = cn("block h-full w-full rounded-card bg-surface p-3 text-left shadow-card ring-1 ring-[#c4c7c7]/15 hover:ring-primary",
            "text-xs font-semibold text-ink-secondary");
          const inside = <><span className={cn("block font-display text-2xl font-bold", n ? TONE[key] ?? "text-ink" : "text-ink-muted")}>{n}</span>{label}</>;
          return (
            <li key={key}>
              {TO_REVIEW.includes(key)
                ? <button type="button" onClick={onReview} className={tile}>{inside}</button>
                : <a href={key === "checks_missed" ? "#surprise" : "#people"} className={tile}>{inside}</a>}
            </li>
          );
        })}
      </ul>
      <p className="mt-2 text-xs text-ink-muted">The same numbers as the WhatsApp Today button and the 10:30 summary.</p>
    </div>
  );
}

/** What needs a look on this day. Each opens that person's day in the calendar. */
export function Alerts({ alerts, day }: { alerts: TodayData["alerts"]; day: string }) {
  return (
    <Card title={`Flag alerts (${alerts.total})`} note={formatDate(day)}>
      {alerts.list.length ? (
        <ul className="grid max-h-96 gap-2 overflow-y-auto lg:grid-cols-2">
          {alerts.list.map((a, i) => (
            <li key={i}>
              <Link href={`${ROOT}/calendar?staff=${a.staff_id}&day=${day}`} className="block h-full rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 text-sm hover:border-amber-400">
                <b className="block text-ink">{a.who}</b>
                <span className="text-ink-secondary">{a.what}</span>
              </Link>
            </li>
          ))}
        </ul>
      ) : <Empty>Nothing needs review on this day.</Empty>}
      {alerts.more ? <p className="mt-2 text-sm text-ink-muted">… and {alerts.more} more below.</p> : null}
    </Card>
  );
}
