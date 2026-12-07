"use client";

import { useMemo, useState } from "react";
import { toast } from "sonner";
import { ChevronDown, ChevronUp, Download, Loader2 } from "lucide-react";
import { AiraLoader } from "@/components/AiraLoader";
import { api, type TelecallingAnalyticsExtended } from "@/lib/api";
import { formatRupees } from "@/lib/reportsApi";
import { istTodayIso } from "@/lib/utils";
import { useAuthRole } from "@/app/dashboard/contexts/AuthRoleContext";
import OutcomeBreakdown from "@/app/dashboard/telecalling/components/sections/OutcomeBreakdown";
import CallsPerHour from "@/app/dashboard/telecalling/components/sections/CallsPerHour";
import {
  RESULTS_PERIODS, canDownloadCalls, canSeeCallCharts, getResults, periodDates, showsMoney, sortResults, talkText,
  type ResultsPeriod, type ResultsResponse, type ResultsSortKey,
} from "@/lib/callIqApi";
import { MobileRecordCard, MobileRecordHeader } from "@/components/MobileRecord";
import { Card, ErrorBox, PeriodPicker, Stat } from "./CallIqShell";
import { callbacksValue, changeLabel, connectPct, inShort } from "./resultsLogic";
import { useCallIqData } from "./useCallIqData";

/** The green one-sentence summary. Nothing is shown when there is nothing to say. */
function InShort({ data, money }: { data: ResultsResponse; money: boolean }) {
  const text = inShort(data.totals, data.callers, money, data.callbacks);
  if (!text) return null;
  return (
    <section className="min-w-0 rounded-card bg-emerald-50 p-4 ring-1 ring-emerald-200">
      <p className="font-label text-xs font-bold uppercase tracking-wide text-emerald-800">In short</p>
      <p className="mt-1 font-label text-sm text-emerald-950">{text}</p>
    </section>
  );
}

function Totals({ data, period, money }: { data: ResultsResponse; period: ResultsPeriod; money: boolean }) {
  const row = data.totals;
  const prev = data.previous;
  const pct = connectPct(row);
  const interested = row.interested ?? 0;
  const visits = row.visits ?? 0;
  const late = data.callbacks;
  return (
    <Card className="bg-primary/5">
      <h2 className="font-display text-base font-bold text-primary">Everyone together</h2>
      <div className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        <Stat label="Calls" value={row.calls} hint={prev ? changeLabel(row.calls, prev.calls, period) : undefined} />
        <Stat label="Connected" value={pct === null ? row.connected : `${row.connected} · ${pct}%`} />
        <Stat label="Interested" value={interested} hint={prev ? changeLabel(interested, prev.interested, period) : undefined} />
        <Stat label="Visits booked" value={visits} hint={prev ? changeLabel(visits, prev.visits, period) : "Booked by phone"} />
        <Stat label="Paid" value={money ? `${row.orders} · ${formatRupees(row.revenue_paise ?? 0)}` : row.orders} hint="Orders sold" />
        {late !== undefined ? (
          <Stat label="Callbacks late" value={callbacksValue(late)} hint={late?.total ? "Scheduled calls" : undefined} />
        ) : null}
      </div>
    </Card>
  );
}

const COLUMNS: { key: ResultsSortKey; label: string; money?: boolean }[] = [
  { key: "name", label: "Telecaller" },
  { key: "calls", label: "Calls" },
  { key: "connected", label: "Connected" },
  { key: "connect_pct", label: "Connected %" },
  { key: "interested", label: "Interested" },
  { key: "talk_seconds", label: "Time on calls" },
  { key: "visits", label: "Visits" },
  { key: "orders", label: "Orders" },
  { key: "revenue_paise", label: "Money", money: true },
];

function PeopleTable({ data, money }: { data: ResultsResponse; money: boolean }) {
  const [sortKey, setSortKey] = useState<ResultsSortKey>("calls");
  const [dir, setDir] = useState<"asc" | "desc">("desc");
  const rows = useMemo(() => sortResults(data.callers, sortKey, dir), [data.callers, sortKey, dir]);
  const columns = COLUMNS.filter((c) => !c.money || money);

  const sortBy = (key: ResultsSortKey) => {
    if (key === sortKey) setDir((d) => (d === "asc" ? "desc" : "asc"));
    else {
      setSortKey(key);
      setDir(key === "name" ? "asc" : "desc");
    }
  };

  return (
    <Card>
      <h2 className="font-display text-base font-bold text-primary">Each telecaller</h2>
      <p className="mt-1 font-label text-xs text-ink-secondary">Tap a column name to sort by it.</p>
      <div className="mt-3 hidden overflow-x-auto md:block">
        <table className="w-full min-w-[680px] border-collapse text-left font-label text-sm">
          <thead>
            <tr className="border-b border-[#c4c7c7]/40">
              {columns.map((c) => (
                <th
                  key={c.key}
                  scope="col"
                  aria-sort={sortKey === c.key ? (dir === "asc" ? "ascending" : "descending") : "none"}
                  className="py-2 pr-3 font-bold text-ink-secondary"
                >
                  <button type="button" onClick={() => sortBy(c.key)} className="inline-flex min-h-10 items-center gap-1 hover:text-primary">
                    {c.label}
                    {sortKey === c.key ? (dir === "asc" ? <ChevronUp size={12} aria-hidden /> : <ChevronDown size={12} aria-hidden />) : null}
                  </button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((p) => (
              <tr key={p.caller_id} className="border-b border-[#c4c7c7]/20 last:border-0">
                <td className="py-2.5 pr-3 font-bold text-primary">{p.name}</td>
                <td className="py-2.5 pr-3">{p.calls}</td>
                <td className="py-2.5 pr-3">{p.connected}</td>
                <td className="py-2.5 pr-3">{connectPct(p) === null ? "No calls" : `${connectPct(p)}%`}</td>
                <td className="py-2.5 pr-3">{p.interested ?? 0}</td>
                <td className="py-2.5 pr-3">{talkText(p.talk_seconds)}</td>
                <td className="py-2.5 pr-3">{p.visits ?? 0}</td>
                <td className="py-2.5 pr-3">{p.orders}</td>
                {money ? <td className="py-2.5 pr-3">{formatRupees(p.revenue_paise ?? 0)}</td> : null}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="mt-3 md:hidden">
        <label htmlFor="results-sort" className="font-label text-xs font-bold text-ink-secondary">Sort by</label>
        <div className="mt-1 flex items-center gap-2">
          <select
            id="results-sort"
            value={sortKey}
            onChange={(e) => {
              const key = e.target.value as ResultsSortKey;
              setSortKey(key);
              setDir(key === "name" ? "asc" : "desc");
            }}
            className="h-9 min-w-0 flex-1 rounded-lg bg-white px-2 font-label text-sm text-on-surface ring-1 ring-[#c4c7c7]/50"
          >
            {columns.map((c) => <option key={c.key} value={c.key}>{c.label}</option>)}
          </select>
          <button
            type="button"
            onClick={() => setDir((d) => (d === "asc" ? "desc" : "asc"))}
            aria-label={dir === "asc" ? "Lowest first. Tap to show highest first" : "Highest first. Tap to show lowest first"}
            className="inline-flex h-9 items-center gap-1 rounded-lg px-3 font-label text-[13px] font-bold text-primary ring-1 ring-[#c4c7c7]/40"
          >
            {dir === "asc" ? <ChevronUp size={14} aria-hidden /> : <ChevronDown size={14} aria-hidden />}
            {dir === "asc" ? "Low first" : "High first"}
          </button>
        </div>
        <div className="mt-3 space-y-2">
          {rows.map((p) => (
            <MobileRecordCard key={p.caller_id} className="p-3">
              <MobileRecordHeader title={p.name} />
              <div className="mt-1.5 grid grid-cols-2 gap-x-3 gap-y-1 font-label text-[13px] text-on-surface">
                <span>Calls {p.calls}</span>
                <span>Connected {p.connected}{connectPct(p) !== null ? ` (${connectPct(p)}%)` : ""}</span>
                <span>Interested {p.interested ?? 0}</span>
                <span>Orders {p.orders}</span>
                {money ? <span>Money {formatRupees(p.revenue_paise ?? 0)}</span> : null}
                <span>Time {talkText(p.talk_seconds)}</span>
                <span>Visits {p.visits ?? 0}</span>
              </div>
            </MobileRecordCard>
          ))}
        </div>
      </div>
    </Card>
  );
}

function DownloadButton({ period }: { period: ResultsPeriod }) {
  const [busy, setBusy] = useState(false);
  const run = async () => {
    const { from, to } = periodDates(period, istTodayIso());
    setBusy(true);
    try {
      await api.analytics.exportTelecallingCsv(from, to);
      toast.success("Download started");
    } catch {
      toast.error("The download did not start. Try again.");
    } finally {
      setBusy(false);
    }
  };
  return (
    <button
      type="button"
      onClick={run}
      disabled={busy}
      className="inline-flex min-h-10 items-center gap-2 rounded-lg px-3 font-label text-sm font-bold text-primary ring-1 ring-[#c4c7c7]/40 hover:bg-black/5 disabled:opacity-50"
    >
      {busy ? <Loader2 size={14} className="animate-spin" aria-hidden /> : <Download size={14} aria-hidden />}
      Download every call
    </button>
  );
}

/** What happened on picked-up calls, and calls by hour: the Reports numbers, for the same days. */
function CallCharts({ period }: { period: ResultsPeriod }) {
  const { data, err } = useCallIqData<TelecallingAnalyticsExtended>(
    () => api.analytics.telecallingExtended(periodDates(period, istTodayIso())),
    `charts:${period}`,
  );
  if (err) return null; // the table above still has every number; the charts are extra
  if (!data) return <AiraLoader inline className="min-h-24" />;
  return (
    <div className="grid gap-3 lg:grid-cols-2">
      <OutcomeBreakdown stats={data} />
      <CallsPerHour stats={data} />
    </div>
  );
}

export function ResultsBoard() {
  const [period, setPeriod] = useState<ResultsPeriod>("today");
  const { data, err, loading, reload } = useCallIqData<ResultsResponse>(() => getResults(period), period);
  const { role, roleSlug, permissions } = useAuthRole();
  const money = showsMoney(data);
  const charts = canSeeCallCharts(role, permissions, roleSlug);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <PeriodPicker label="Days to look at" options={RESULTS_PERIODS} value={period} onChange={setPeriod} />
        {canDownloadCalls(role, permissions) ? <DownloadButton period={period} /> : null}
      </div>
      {err ? <ErrorBox message={err} onRetry={reload} /> : null}
      {loading && !data ? <AiraLoader inline className="min-h-40" /> : null}
      {data ? (
        data.callers.length === 0 ? (
          <Card><p className="font-label text-sm text-ink-secondary">No telecallers to show yet.</p></Card>
        ) : (
          <div className="space-y-3">
            <InShort data={data} money={money} />
            <Totals data={data} period={period} money={money} />
            <PeopleTable data={data} money={money} />
            {charts ? <CallCharts period={period} /> : null}
            <p className="font-label text-xs text-ink-secondary">
              Paid = orders marked sold by this person in Orders, counted on the day they were paid. Connected means the telecaller marked the call as connected. A visit counts for the person who booked it, on the day they booked it. Time on calls adds up each call&apos;s recorded length.
            </p>
          </div>
        )
      ) : null}
    </div>
  );
}
