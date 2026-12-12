"use client";

import { useMemo, useState } from "react";
import Link from "next/link";
import useSWR from "swr";
import { ChevronDown, ChevronRight, Download, Search } from "lucide-react";
import { toast } from "sonner";
import { Select } from "@/components/ui/Select";
import { MobileRecordCard, MobileRecordField, MobileRecordGrid } from "@/components/MobileRecord";
import { api, type SmsCampaign, type SmsMessageFilters, type SmsReportSummary } from "@/lib/api";
import { Pagination } from "@/components/ui/Pagination";
import { PAGE_SIZE } from "@/lib/pagination";
import { cn } from "@/lib/utils";
import { CampaignDetail } from "./CampaignDetail";
import { summarize } from "./DashboardCards";
import {
  MESSAGE_STATUSES,
  REPORT_PERIODS,
  campaignNeedsUpdates,
  campaignStage,
  clampRange,
  dailyBars,
  SMS_CHART_COLORS,
  defaultRange,
  dltReason,
  formatCount,
  formatIst,
  friendlyError,
  istDateString,
  maxToFor,
  onTheWayCount,
  sendProgress,
  statusLabel,
} from "./helpers";
import { accountView, apiSentCount, outcomeCounts, providerTotals, toApiLogRow, type ApiLogRow, type ApiOutcome } from "./apiLogs";
import { MessageStatus, messageTime } from "./MessageStatus";
import { useSms } from "./SmsShell";
import { missingDaysNote, OPERATOR_DOWN_NOTE, useAccountDays } from "./useAccountDays";
import { Badge, Btn, Card, Empty, Field, LoadError, Notice, Skeleton, TableWrap, inputCls, tdCls, thCls } from "./ui";
import { usePerm } from "./usePerm";

const LOGS_DAYS = 3;
/** Rows per page of the operator's log; the outcome filter and counts cover the page that is loaded. */
const LOGS_PAGE = 100;
const heading = "text-xs font-bold uppercase tracking-wider text-[#64748b]";

/**
 * Delivery Reports, top to bottom: pick a period → four totals → your sends (click one for its
 * messages) → every message in the period → the operator's raw log, folded away, for SMS your own
 * app sent with the API key.
 */
export function ReportsTab() {
  const { reloadBalance } = useSms();
  const today = useMemo(() => istDateString(new Date()), []);
  const [days, setDays] = useState<number>(7);
  const [openSend, setOpenSend] = useState<string | null>(null);
  const range = useMemo(() => defaultRange(today, days), [today, days]);
  // Same key as <Totals>, so SWR shares the one request.
  const summary = useSWR(["sms:summary", range.from, range.to], () => api.sms.reportSummary(range.from, range.to), {
    keepPreviousData: true,
    revalidateOnFocus: false,
  });
  const hasApiSends = apiSentCount(summary.data, summarize(summary.data?.anril).sent) > 0;

  if (openSend) {
    return <CampaignDetail id={openSend} onBack={() => setOpenSend(null)} onChanged={reloadBalance} />;
  }

  return (
    <div className="space-y-5">
      <div role="radiogroup" aria-label="Period" className="inline-flex rounded-xl bg-[#f1f5f9] p-1">
        {REPORT_PERIODS.map((p) => (
          <button
            key={p.days}
            type="button"
            role="radio"
            aria-checked={days === p.days}
            onClick={() => setDays(p.days)}
            className={cn(
              "h-9 rounded-lg px-4 text-sm",
              days === p.days ? "bg-white font-bold text-[#0A1528] shadow-sm" : "font-semibold text-[#64748b] hover:text-[#0A1528]",
            )}
          >
            {p.label}
          </button>
        ))}
      </div>
      <Totals range={range} />
      <Sends onOpen={setOpenSend} />
      <Messages range={range} />
      <ApiLogs openByDefault={hasApiSends} />
    </div>
  );
}

function Totals({ range }: { range: { from: string; to: string } }) {
  const { data, error, isLoading, mutate } = useSWR(["sms:summary", range.from, range.to], () => api.sms.reportSummary(range.from, range.to), {
    keepPreviousData: true,
    revalidateOnFocus: false,
  });
  const s = summarize(data?.anril);
  const { whole } = accountView(data, s);
  const chart = useAccountDays(data, range, whole);
  if (isLoading && !data) return <Skeleton className="h-24" />;
  if (error && !data) return <LoadError message={friendlyError(error, "Check your connection.")} onRetry={() => void mutate()} />;
  const waiting = onTheWayCount(data?.anril);
  const held = data?.held ?? 0;
  const account = providerTotals(data?.bulk9 ?? null);
  const fromApp = apiSentCount(data, s.sent);
  const tiles: { label: string; value: string; note?: string; tone?: string }[] = [
    { label: "Sent", value: formatCount(s.sent), note: "Handed to the operator" },
    { label: "Delivered", value: formatCount(s.delivered), note: s.pct != null ? `${s.pct}% of sent` : undefined, tone: "text-[#036b6e]" },
    { label: "Failed", value: formatCount(s.failed), tone: s.failed > 0 ? "text-[#b4232f]" : undefined },
    {
      label: "Waiting for delivery",
      value: formatCount(waiting),
      note: held > 0 ? `${formatCount(held)} held till 10 AM (night rule)` : waiting > 0 ? "No phone receipt yet" : undefined,
      tone: held > 0 ? "text-[#a16207]" : undefined,
    },
  ];
  return (
    <div className="space-y-3">
      {account && <p className={heading}>Sent from Anril</p>}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {tiles.map((t) => (
          <Card key={t.label} className="px-4 py-3.5">
            <p className="text-xs font-semibold text-[#64748b]">{t.label}</p>
            <p className={cn("mt-1 font-display text-2xl font-bold text-[#0A1528]", t.tone)}>{t.value}</p>
            {t.note && <p className="mt-0.5 text-xs text-[#64748b]">{t.note}</p>}
          </Card>
        ))}
      </div>
      {waiting > 0 && (
        <p className="text-xs text-[#64748b]">
          Sent counts every SMS handed to the operator, so the ones still waiting are in it too. They move to Delivered or
          Failed when the phone network sends back its receipt.
        </p>
      )}
      {account && (
        <Card className="px-4 py-3.5">
          <p className={heading}>Whole SMS account · the operator&apos;s own count</p>
          <p className="mt-1.5 text-sm text-[#0A1528]">
            <b>{formatCount(account.sent)}</b> sent · <b className="text-[#036b6e]">{formatCount(account.delivered)}</b> delivered ·{" "}
            <b className={account.failed > 0 ? "text-[#b4232f]" : undefined}>{formatCount(account.failed)}</b> failed ·{" "}
            <b>{formatCount(account.waiting)}</b> waiting
          </p>
          <p className="mt-1 text-xs text-[#64748b]">
            {fromApp > 0
              ? `${formatCount(fromApp)} of these came from your own app (API key). Each one is listed under "SMS sent from your own app" below.`
              : "Includes SMS your own app sends with the API key."}
          </p>
        </Card>
      )}
      {chart.days === null ? (
        <Skeleton className="h-56" />
      ) : (
        chart.days.length > 1 && <DailyChart days={chart.days} whole={whole} note={data?.error ? OPERATOR_DOWN_NOTE : missingDaysNote(chart.missing)} />
      )}
    </div>
  );
}

const CHART_COLORS = SMS_CHART_COLORS;

/**
 * SMS per day (delivered / failed / waiting stacked) and OTPs per day, one column per Indian day.
 * `whole` = the SMS bars are the whole account, which already includes the Anril OTPs drawn beside them.
 */
function DailyChart({ days, whole, note }: { days: NonNullable<SmsReportSummary["daily"]>; whole: boolean; note: string | null }) {
  const bars = dailyBars(days);
  const totalOtp = bars.reduce((n, b) => n + b.otp, 0);
  const totalSms = bars.reduce((n, b) => n + b.sms, 0);
  const narrow = bars.length > 10;
  return (
    <Card className="p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className={heading}>By day</h2>
        <div className="flex flex-wrap gap-3 text-xs text-[#64748b]">
          {(["delivered", "failed", "waiting"] as const).map((k) => (
            <span key={k} className="inline-flex items-center gap-1.5">
              <span className="h-2.5 w-2.5 rounded-sm" style={{ background: CHART_COLORS[k] }} />
              {k === "waiting" ? "Waiting" : k === "delivered" ? "Delivered" : "Failed"}
            </span>
          ))}
          {(!whole || totalOtp > 0) && (
            <span className="inline-flex items-center gap-1.5">
              <span className="h-2.5 w-2.5 rounded-sm" style={{ background: CHART_COLORS.otp }} />
              {whole ? "Anril OTPs (also in the total)" : "OTPs"}
            </span>
          )}
        </div>
      </div>
      {totalSms + totalOtp === 0 ? (
        <p className="py-8 text-center text-sm text-[#64748b]">{note ? "Nothing sent from Anril in this period." : "Nothing sent in this period."}</p>
      ) : (
        <div className="mt-4 overflow-x-auto">
          <div className="flex min-w-full items-end gap-1.5" style={{ minWidth: narrow ? bars.length * 22 : undefined }}>
            {bars.map((b, i) => (
              <div key={b.day} className="flex min-w-0 flex-1 flex-col items-center gap-1">
                <div className="flex h-32 w-full items-end justify-center gap-0.5">
                  <div
                    className="flex w-full max-w-[28px] flex-col-reverse overflow-hidden rounded-t"
                    style={{ height: `${b.smsPct}%` }}
                    title={`${b.label}: ${b.delivered} delivered, ${b.failed} failed, ${b.waiting} waiting`}
                  >
                    {b.sms > 0 && (["delivered", "failed", "waiting"] as const).map((k) =>
                      b[k] > 0 ? <span key={k} style={{ height: `${(b[k] / b.sms) * 100}%`, background: CHART_COLORS[k] }} /> : null,
                    )}
                  </div>
                  {totalOtp > 0 && (
                    <div className="w-full max-w-[10px] rounded-t" style={{ height: `${b.otpPct}%`, background: CHART_COLORS.otp }} title={`${b.label}: ${b.otp} OTPs`} />
                  )}
                </div>
                {!narrow && <span className="text-[11px] font-semibold text-[#0A1528]">{b.sms > 0 ? formatCount(b.sms) : ""}</span>}
                {!narrow || i % 5 === 0 ? (
                  <span className="whitespace-nowrap text-[10px] text-[#64748b]">{b.label}</span>
                ) : (
                  <span className="text-[10px]">&nbsp;</span>
                )}
              </div>
            ))}
          </div>
        </div>
      )}
      <p className="mt-3 text-xs text-[#64748b]">
        {whole
          ? `${formatCount(totalSms)} SMS on your whole SMS account in this period, your own app's included.${totalOtp > 0 ? ` That includes ${formatCount(totalOtp)} Anril ${totalOtp === 1 ? "OTP" : "OTPs"}.` : ""}`
          : `${formatCount(totalSms)} SMS and ${formatCount(totalOtp)} OTPs sent from Anril in this period.`}
      </p>
      {note && <p className="mt-1 text-xs text-[#a16207]">{note}</p>}
    </Card>
  );
}

function Sends({ onOpen }: { onOpen: (id: string) => void }) {
  const { canManage } = usePerm();
  const [offset, setOffset] = useState(0);
  const { data, error, isLoading, mutate } = useSWR(["sms:campaigns", offset], () => api.sms.campaigns(51, offset), {
    refreshInterval: (d) => (d?.campaigns.some(campaignNeedsUpdates) ? 15_000 : 0),
  });
  const fetched = data?.campaigns ?? [];
  const list = fetched.slice(0, 50);
  return (
    <Card>
      <div className="flex flex-wrap items-center justify-between gap-2 px-4 pb-2 pt-4 sm:px-5">
        <h2 className={heading}>Your sends</h2>
        <span className="text-xs text-[#64748b]">Click one to see who got it</span>
      </div>
      {isLoading && !data ? (
        <Skeleton className="m-4 h-32" />
      ) : error && !data ? (
        <LoadError message={friendlyError(error, "Check your connection.")} onRetry={() => void mutate()} />
      ) : list.length === 0 ? (
        <div className="px-4 py-10 text-center">
          <p className="text-sm font-semibold text-[#0A1528]">Nothing sent yet.</p>
          {canManage && (
            <Link href="/dashboard/sms/send" className="mt-2 inline-block text-sm font-bold text-primary hover:underline">
              Send your first SMS →
            </Link>
          )}
        </div>
      ) : (
        <ul className="divide-y divide-[#f1f5f9]">
          {list.map((c) => (
            <SendRow key={c.id} c={c} onOpen={() => onOpen(c.id)} />
          ))}
        </ul>
      )}
      {(offset > 0 || fetched.length > 50) && (
        <div className="flex items-center justify-between gap-2 border-t border-[#f1f5f9] px-4 py-3 text-xs text-[#64748b]">
          <span>Page {Math.floor(offset / 50) + 1}</span>
          <div className="flex gap-2">
            <Btn variant="outline" className="h-8 text-xs" disabled={offset === 0} onClick={() => setOffset((o) => Math.max(0, o - 50))}>
              Previous
            </Btn>
            <Btn variant="outline" className="h-8 text-xs" disabled={fetched.length <= 50} onClick={() => setOffset((o) => o + 50)}>
              Next
            </Btn>
          </div>
        </div>
      )}
    </Card>
  );
}

function SendRow({ c, onOpen }: { c: SmsCampaign; onOpen: () => void }) {
  const p = sendProgress(c.counts, c.total);
  const stage = campaignStage(c, new Date());
  const scheduled = c.status === "scheduled";
  return (
    <li>
      <button type="button" onClick={onOpen} className="flex w-full flex-wrap items-center gap-x-6 gap-y-2 px-4 py-3.5 text-left hover:bg-[#f8fafc] sm:px-5">
        <div className="min-w-0 flex-1 basis-56">
          <p className="truncate text-sm font-bold text-[#0A1528]">{c.name}</p>
          <p className="mt-0.5 text-xs text-[#64748b]">
            {scheduled && c.send_at ? `Goes out ${formatIst(c.send_at)}` : formatIst(c.created_at)} · {formatCount(c.total)} number{c.total === 1 ? "" : "s"}
          </p>
        </div>
        {!scheduled && c.total > 0 && (
          <div className="w-full sm:w-56">
            <div className="flex justify-between text-xs">
              <span className="font-semibold text-[#0A1528]">
                {formatCount(p.delivered)} delivered{p.pct != null && <span className="font-normal text-[#64748b]"> · {p.pct}%</span>}
              </span>
              {p.failed > 0 && <span className="font-semibold text-[#b4232f]">{formatCount(p.failed)} failed</span>}
            </div>
            <div className="mt-1.5 flex h-1.5 overflow-hidden rounded-full bg-[#e9edf2]" aria-hidden>
              <span className="bg-[#038285]" style={{ width: `${(p.delivered / c.total) * 100}%` }} />
              <span className="bg-[#e11d48]" style={{ width: `${(p.failed / c.total) * 100}%` }} />
            </div>
          </div>
        )}
        <Badge tone={stage.tone}>{stage.label}</Badge>
        <ChevronRight size={16} className="hidden shrink-0 text-[#94a3b8] sm:block" />
      </button>
    </li>
  );
}

function Messages({ range }: { range: { from: string; to: string } }) {
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const [exporting, setExporting] = useState(false);
  const filters: SmsMessageFilters = { from: range.from, to: range.to, status: status || undefined, search: query || undefined };

  const { data, error, isLoading, mutate } = useSWR(["sms:messages", filters, offset], () => api.sms.messages({ ...filters, limit: PAGE_SIZE, offset }), {
    keepPreviousData: true,
    revalidateOnFocus: false,
    refreshInterval: (current) => (current?.messages.some((m) => ["queued", "sending", "submitted", "unknown"].includes(m.status)) ? 10_000 : 0),
  });
  const rows = data?.messages ?? [];

  async function exportCsv() {
    setExporting(true);
    try {
      await api.sms.exportMessagesCsv(filters);
    } catch (err) {
      toast.error(friendlyError(err, "Couldn't export"));
    } finally {
      setExporting(false);
    }
  }

  return (
    <Card>
      <div className="flex flex-wrap items-center gap-3 px-4 pb-3 pt-4 sm:px-5">
        <h2 className={cn(heading, "mr-auto")}>Every message</h2>
        <form
          className="relative"
          onSubmit={(e) => {
            e.preventDefault();
            setOffset(0);
            setQuery(search.trim());
          }}
        >
          <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-[#64748b]" />
          <input
            aria-label="Search by number or message"
            className={cn(inputCls, "h-9 w-56 pl-9")}
            placeholder="Number or message, then Enter"
            value={search}
            onChange={(e) => {
              setSearch(e.target.value);
              if (!e.target.value) setQuery("");
            }}
          />
        </form>
        <Select
          aria-label="Status"
          size="sm"
          className="h-9 w-40"
          value={status}
          onChange={(v) => {
            setOffset(0);
            setStatus(v);
          }}
          options={[{ value: "", label: "All statuses" }, ...MESSAGE_STATUSES.map((s) => ({ value: s, label: statusLabel(s) }))]}
        />
        <Btn variant="outline" className="h-9" busy={exporting} onClick={() => void exportCsv()}>
          <Download size={14} /> Export
        </Btn>
      </div>

      {isLoading && !data ? (
        <Skeleton className="m-4 h-48" />
      ) : error && !data ? (
        <LoadError message={friendlyError(error, "Check your connection.")} onRetry={() => void mutate()} />
      ) : rows.length === 0 ? (
        <Empty title={query || status ? "No messages match." : "No messages in this period."} />
      ) : (
        <>
          <div className="hidden md:block">
            <TableWrap>
              <table className="w-full min-w-[760px]">
                <thead>
                  <tr className="border-b border-[#f1f5f9]">
                    <th className={thCls}>Name</th>
                    <th className={thCls}>Number</th>
                    <th className={thCls}>Status</th>
                    <th className={thCls}>SMS</th>
                    <th className={thCls}>Time (IST)</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((m) => (
                    <tr key={m.id} className="border-b border-[#f1f5f9] last:border-0">
                      <td className={tdCls}>{m.lead_name || "—"}</td>
                      <td className={`${tdCls} whitespace-nowrap`}>{m.phone}</td>
                      <td className={tdCls}>
                        <MessageStatus m={m} />
                      </td>
                      <td className={tdCls}>{m.sms_count ?? "—"}</td>
                      <td className={`${tdCls} whitespace-nowrap`}>{messageTime(m)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </TableWrap>
          </div>
          <div className="space-y-3 p-3 md:hidden">
            {rows.map((m) => (
              <MobileRecordCard key={m.id}>
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <p className="truncate text-sm font-bold text-[#0A1528]">{m.lead_name || m.phone}</p>
                    <p className="text-xs text-[#64748b]">{m.phone}</p>
                  </div>
                  <MessageStatus m={m} />
                </div>
                <MobileRecordGrid>
                  <MobileRecordField label="SMS" value={m.sms_count ?? "—"} />
                  <MobileRecordField className="col-span-2" label="Time (IST)" value={messageTime(m)} />
                </MobileRecordGrid>
              </MobileRecordCard>
            ))}
          </div>
          <Pagination page={Math.floor(offset / PAGE_SIZE) + 1} total={data?.total ?? 0} onPageChange={(p) => setOffset((p - 1) * PAGE_SIZE)} noun="messages" />
        </>
      )}
    </Card>
  );
}

/** SMS your own app sent with the API key never pass through Anril, so only the operator's log has them. */
function ApiLogs({ openByDefault }: { openByDefault: boolean }) {
  // null until clicked: follows the data (open when the app sent anything) until the user chooses.
  const [chosen, setChosen] = useState<boolean | null>(null);
  const open = chosen ?? openByDefault;
  const setOpen = (fn: (o: boolean) => boolean) => setChosen(fn(open));
  return (
    <Card>
      <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)} className="flex w-full items-center gap-2 px-4 py-3.5 text-left sm:px-5">
        {open ? <ChevronDown size={16} className="text-[#64748b]" /> : <ChevronRight size={16} className="text-[#64748b]" />}
        <span className="text-sm font-bold text-[#0A1528]">SMS sent from your own app (API)</span>
        <span className="hidden text-xs text-[#64748b] sm:inline">· sent, delivered or failed and why, from the operator · {LOGS_DAYS} days at a time</span>
      </button>
      {open && <LogsBody />}
    </Card>
  );
}

function LogsBody() {
  const today = useMemo(() => istDateString(new Date()), []);
  // Opens on today: the operator lists oldest first, 100 a page, so a 3-day window would open on the oldest day.
  const [range, setRange] = useState(() => defaultRange(today, 1));
  const [page, setPage] = useState(1);
  const [show, setShow] = useState<"all" | ApiOutcome>("all");
  const [appOnly, setAppOnly] = useState(true);
  const { data, error, isLoading, mutate } = useSWR(["sms:logs", range.from, range.to, page], () => api.sms.reportLogs(range.from, range.to, page, LOGS_PAGE), {
    keepPreviousData: true,
    revalidateOnFocus: false,
  });
  const raw = useMemo(() => data?.logs ?? [], [data]);
  // Newest first within the page (the operator sends them oldest first).
  const all = useMemo(() => raw.map(toApiLogRow).reverse(), [raw]);
  const scoped = appOnly ? all.filter((r) => r.source === "app") : all;
  const counts = outcomeCounts(scoped);
  const logs = show === "all" ? scoped : scoped.filter((r) => r.outcome === show);
  return (
    <div className="border-t border-[#f1f5f9]">
      <div className="flex flex-wrap items-end gap-3 px-4 py-3 sm:px-5">
        <Field label="From">
          <input
            type="date"
            className={inputCls}
            value={range.from}
            max={today}
            onChange={(e) => {
              if (!e.target.value) return;
              setPage(1);
              setRange(clampRange({ ...range, from: e.target.value }, "from", LOGS_DAYS, today));
            }}
          />
        </Field>
        <Field label="To">
          <input
            type="date"
            className={inputCls}
            value={range.to}
            min={range.from}
            max={maxToFor(range.from, LOGS_DAYS, today)}
            onChange={(e) => {
              if (!e.target.value) return;
              setPage(1);
              setRange(clampRange({ ...range, to: e.target.value }, "to", LOGS_DAYS, today));
            }}
          />
        </Field>
      </div>
      {isLoading && !data ? (
        <Skeleton className="m-4 h-32" />
      ) : error && !data ? (
        <LoadError message={friendlyError(error, "Check your connection.")} onRetry={() => void mutate()} />
      ) : (
        <>
          {data?.error && <Notice tone="warn" className="m-4">{data.error}</Notice>}
          <div className="flex flex-wrap items-center gap-2 px-4 pb-3 sm:px-5">
            {(["all", "delivered", "failed", "waiting"] as const).map((k) => (
              <button
                key={k}
                type="button"
                aria-pressed={show === k}
                onClick={() => setShow(k)}
                className={cn(
                  "h-8 rounded-full border px-3 text-xs font-semibold",
                  show === k ? "border-[#0A1528] bg-[#0A1528] text-white" : "border-[#e2e8f0] text-[#475569] hover:border-[#94a3b8]",
                )}
              >
                {OUTCOME_LABEL[k]} · {formatCount(k === "all" ? scoped.length : counts[k])}
              </button>
            ))}
            <label className="ml-auto flex items-center gap-2 text-xs text-[#475569]">
              <input type="checkbox" checked={appOnly} onChange={(e) => setAppOnly(e.target.checked)} />
              Only SMS from your app
            </label>
          </div>
          {logs.length === 0 ? (
            data?.error ? null : <Empty title={show === "all" ? "No SMS in these days." : `No ${OUTCOME_LABEL[show].toLowerCase()} SMS on this page.`} />
          ) : (
            <>
            <div className="space-y-3 p-3 md:hidden">
              {logs.map((row) => (
                <MobileRecordCard key={row.key} className="p-3">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-[#0A1528]">{row.mobile || "—"}</span>
                    <OutcomeBadge outcome={row.outcome} />
                  </div>
                  <MobileRecordGrid>
                    <MobileRecordField label="Sent" value={formatIst(row.sentAt)} />
                    <MobileRecordField label="Sender" value={row.sender || "—"} />
                    <MobileRecordField label="Details" className="col-span-2 break-words" value={<ApiDetail row={row} />} />
                    <MobileRecordField label="Request ID" className="col-span-2 break-all" value={row.requestId || "—"} />
                  </MobileRecordGrid>
                </MobileRecordCard>
              ))}
            </div>
            <div className="hidden md:block">
            <TableWrap>
              <table className="w-full min-w-[760px]">
                <thead>
                  <tr className="border-b border-[#f1f5f9]">
                    {["Number", "Sent", "Status", "Details", "Sender", "Request ID"].map((h) => (
                      <th key={h} className={thCls}>
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {logs.map((row) => (
                    <tr key={row.key} className="border-b border-[#f1f5f9] last:border-0">
                      <td className={`${tdCls} whitespace-nowrap font-semibold`}>
                        {row.mobile || "—"}
                        {row.source === "anril" && <span className="block text-[10.5px] font-normal text-[#94a3b8]">Sent by Anril</span>}
                      </td>
                      <td className={`${tdCls} whitespace-nowrap`}>{formatIst(row.sentAt)}</td>
                      <td className={tdCls}>
                        <OutcomeBadge outcome={row.outcome} />
                      </td>
                      <td className={`${tdCls} max-w-[300px] break-words`}>
                        <ApiDetail row={row} />
                      </td>
                      <td className={tdCls}>{row.sender || "—"}</td>
                      <td className={`${tdCls} font-mono text-xs`}>{row.requestId || "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </TableWrap>
            </div>
            </>
          )}
          {raw.length >= LOGS_PAGE && (
            <p className="px-4 pb-2 text-xs text-[#64748b] sm:px-5">Counts and filters cover the {LOGS_PAGE} SMS on this page, the earliest in these dates. Later ones are on the next page.</p>
          )}
          <div className="flex items-center justify-between border-t border-[#f1f5f9] px-4 py-3 text-xs text-[#64748b]">
            <span>Page {page}</span>
            <div className="flex gap-2">
              <Btn variant="outline" className="h-8 text-xs" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>
                Previous
              </Btn>
              <Btn variant="outline" className="h-8 text-xs" disabled={raw.length < LOGS_PAGE} onClick={() => setPage((p) => p + 1)}>
                Next
              </Btn>
            </div>
          </div>
        </>
      )}
    </div>
  );
}


const OUTCOME_LABEL: Record<"all" | ApiOutcome, string> = { all: "All", delivered: "Delivered", failed: "Failed", waiting: "Waiting" };
const OUTCOME_TONE = { delivered: "success", failed: "danger", waiting: "info" } as const;

function OutcomeBadge({ outcome }: { outcome: ApiOutcome }) {
  return <Badge tone={OUTCOME_TONE[outcome]}>{OUTCOME_LABEL[outcome]}</Badge>;
}

/** Delivered: when the phone got it. Failed: why, in plain English, with the operator's code under it. Waiting: no receipt yet. */
function ApiDetail({ row }: { row: ApiLogRow }) {
  if (row.outcome === "delivered") return <>{row.deliveredAt ? `Reached the phone ${formatIst(row.deliveredAt)}` : "Reached the phone"}</>;
  if (row.outcome === "waiting") return <span className="text-[#64748b]">No phone receipt yet{row.status ? ` (${row.status})` : ""}</span>;
  const reason = dltReason(row.reason || row.status);
  if (!reason.text) return <>Failed, no reason given by the operator</>;
  return (
    <span title={reason.code ?? undefined}>
      {reason.text}
      {reason.code && reason.code.toLowerCase() !== reason.text.toLowerCase() && <span className="block text-[10px] text-[#94a3b8]">{reason.code}</span>}
    </span>
  );
}
