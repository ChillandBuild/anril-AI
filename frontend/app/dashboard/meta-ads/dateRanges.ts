import { formatDate } from "@/lib/utils";

/** Day math for the dates menu. Every day is a "YYYY-MM-DD" string and every month "YYYY-MM", so they compare as text. */

export function isoLocal(date: Date) {
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

export function addDays(iso: string, days: number) {
  const [year, month, day] = iso.split("-").map(Number);
  return isoLocal(new Date(year, month - 1, day + days));
}

export function shiftMonth(month: string, by: number) {
  const [year, number] = month.split("-").map(Number);
  return isoLocal(new Date(year, number - 1 + by, 1)).slice(0, 7);
}

/** The days of a month, and how many empty cells come before the 1st in a week that starts on Sunday. */
export function monthDays(month: string) {
  const [year, number] = month.split("-").map(Number);
  const count = new Date(year, number, 0).getDate();
  return {
    lead: new Date(year, number - 1, 1).getDay(),
    days: Array.from({ length: count }, (_, index) => `${month}-${String(index + 1).padStart(2, "0")}`),
  };
}

/** Two tapped days as a range, whichever was tapped first. */
export function rangeOf(one: string, other: string) {
  return one <= other ? { from: one, to: other } : { from: other, to: one };
}

export type DatePreset = { label: string; from: string; to: string };

/** The quick choices. `firstDay` is where the account's ad data starts; "Everything" needs it. */
export function datePresets(now: Date, firstDay: string): DatePreset[] {
  const today = isoLocal(now);
  const thisMonth = `${today.slice(0, 7)}-01`;
  return [
    { label: "Last 7 days", from: addDays(today, -6), to: today },
    { label: "Last 30 days", from: addDays(today, -29), to: today },
    { label: "This month", from: thisMonth, to: today },
    { label: "Last month", from: `${shiftMonth(today.slice(0, 7), -1)}-01`, to: addDays(thisMonth, -1) },
    ...(firstDay ? [{ label: "Everything", from: firstDay, to: today }] : []),
  ];
}

/** "2026-08-01" -> "1 Aug 2026" (or "1 Aug" without the year, when it is this year). */
export function shortDay(iso: string, withYear = true) {
  return formatDate(new Date(`${iso.slice(0, 10)}T00:00:00`), withYear ? undefined : { short: true });
}

export function rangeLabel(from: string, to: string) {
  if (!from || !to) return "Pick dates";
  if (from === to) return shortDay(to);
  // The year is shown once, at the end, unless the range crosses into another year.
  const start = from.slice(0, 4) === to.slice(0, 4) ? shortDay(from).replace(/ \d{4}$/, "") : shortDay(from);
  return `${start} – ${shortDay(to)}`;
}
