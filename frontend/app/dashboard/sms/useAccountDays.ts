"use client";

import useSWR from "swr";
import { api, type SmsReportDay, type SmsReportSummary } from "@/lib/api";
import { accountDays } from "./apiLogs";

/**
 * Days for the daily charts. A client who only sends from Anril keeps Anril's own days and costs no extra
 * request; when the account has other SMS (`whole`), each day comes from the operator.
 * `days` is null while those load, so the chart never flashes an empty week first.
 */
export function useAccountDays(
  summary: SmsReportSummary | undefined,
  range: { from: string; to: string },
  whole: boolean,
): { days: SmsReportDay[] | null; missing: number } {
  const own = summary?.daily ?? [];
  const needed = whole && own.length > 1;
  const { data, error } = useSWR(needed ? ["sms:daily", range.from, range.to] : null, () => api.sms.reportDaily(range.from, range.to), {
    revalidateOnFocus: false,
    shouldRetryOnError: false,
  });
  if (!needed) return { days: own, missing: 0 };
  // Just after the period changes, `summary` can still be the old period's: don't match its days to the new ones.
  const stale = own[0].day !== range.from || own[own.length - 1].day !== range.to;
  if (stale || (!data && !error)) return { days: null, missing: 0 };
  return accountDays(own, data?.days ?? [], summary?.held_days);
}

/** Said when the operator's total could not be read at all. */
export const OPERATOR_DOWN_NOTE = "Couldn't reach the SMS operator, so this counts only SMS sent from Anril.";

/** Said under a chart that had to fall back to Anril's own count for some days; null when it didn't. */
export function missingDaysNote(missing: number): string | null {
  if (missing === 0) return null;
  return `The SMS operator didn't answer for ${missing === 1 ? "1 day" : `${missing} days`}, so ${missing === 1 ? "it shows" : "they show"} only SMS sent from Anril.`;
}
