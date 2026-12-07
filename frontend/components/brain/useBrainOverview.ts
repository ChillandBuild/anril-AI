"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { apiFetch } from "@/lib/api";
import { aiSetupApi, type ReportCard } from "@/lib/aiSetupApi";
import type { BrainOverviewData } from "./types";

/** The report card gets this long to arrive before the page opens without it. */
export const REPORT_GRACE_MS = 3000;

export interface BrainOverviewState {
  overview: BrainOverviewData | null;
  report: ReportCard | null;
  /** Holds the page's skeleton: the overview, plus the report card for at most REPORT_GRACE_MS. */
  isLoading: boolean;
  /** The report card has not settled yet; its tiles show their own fixed-height skeleton. */
  reportPending: boolean;
  /** The overview request failed. Never swallowed: the Overview tab shows it with "Try again". */
  error: string | null;
  retry: () => void;
  /** Lets the goals editor write its saved goals back without refetching. */
  setOverview: (updater: (prev: BrainOverviewData | null) => BrainOverviewData | null) => void;
}

export function useBrainOverview(enabled: boolean): BrainOverviewState {
  const [overview, setOverviewState] = useState<BrainOverviewData | null>(null);
  const [report, setReport] = useState<ReportCard | null>(null);
  const [overviewDone, setOverviewDone] = useState(false);
  const [reportDone, setReportDone] = useState(false);
  const [graceOver, setGraceOver] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const seq = useRef(0);
  // After the first load settles, a retry refreshes in place; the page never goes back to its skeleton.
  const settledOnce = useRef(false);

  useEffect(() => {
    if (!enabled) return;
    const mine = ++seq.current;
    const live = () => seq.current === mine;
    if (!settledOnce.current) {
      setOverviewDone(false);
      setReportDone(false);
      setGraceOver(false);
    }
    apiFetch<BrainOverviewData>("/api/v1/brain/overview")
      .then((d) => { if (live()) { setOverviewState(d); setError(null); } })
      .catch((e: unknown) => { if (live()) setError(e instanceof Error ? e.message : "Couldn't load the overview."); })
      .finally(() => { if (live()) { settledOnce.current = true; setOverviewDone(true); } });
    aiSetupApi.reportCard("7d")
      .then((r) => { if (live()) setReport(r); })
      .catch(() => {})
      .finally(() => { if (live()) setReportDone(true); });
    const timer = window.setTimeout(() => { if (live()) setGraceOver(true); }, REPORT_GRACE_MS);
    return () => { window.clearTimeout(timer); seq.current += 1; };
  }, [enabled, attempt]);

  const retry = useCallback(() => setAttempt((n) => n + 1), []);
  const setOverview = useCallback(
    (updater: (prev: BrainOverviewData | null) => BrainOverviewData | null) => setOverviewState(updater),
    [],
  );

  return {
    overview,
    report,
    isLoading: enabled && (!overviewDone || (!reportDone && !graceOver)),
    reportPending: enabled && !reportDone,
    error,
    retry,
    setOverview,
  };
}
