"use client";
import { useState } from "react";
import useSWR from "swr";
import { AlertTriangle, CheckCircle2, Info, RefreshCw, XCircle } from "lucide-react";
import { developerFetch } from "@/lib/developer";
import { relTime } from "@/lib/operator";

type Source = "payments" | "otp" | "sms" | "pages" | "channels";
type Level = "error" | "warning" | "info";

interface LogItem {
  source: Source;
  level: Level;
  title: string;
  detail: string;
  tenant_id: string | null;
  business: string | null;
  count: number;
  last_at: string;
}

interface LogsResponse {
  days: number;
  items: LogItem[];
  /** Sources the server could not read this time. */
  unavailable: Source[];
}

const SOURCES: Record<Source, string> = {
  payments: "Razorpay webhooks",
  otp: "OTP updates",
  sms: "SMS delivery reports",
  pages: "Dashboard pages",
  channels: "Channel tokens",
};

const LEVELS: Record<Level, { label: string; badge: string; Icon: typeof XCircle }> = {
  error: { label: "Failed", badge: "bg-rose-50 text-rose-700", Icon: XCircle },
  warning: { label: "Retrying", badge: "bg-amber-50 text-amber-700", Icon: AlertTriangle },
  info: { label: "Note", badge: "bg-surface-mid text-ink-secondary", Icon: Info },
};

const RANGES = [
  { days: 1, label: "24 hours" },
  { days: 7, label: "7 days" },
  { days: 30, label: "30 days" },
];

export default function LogsPage() {
  const [days, setDays] = useState(7);
  const { data, error, isLoading, isValidating, mutate } = useSWR<LogsResponse, Error>(
    ["developer:logs", days],
    () => developerFetch<LogsResponse>(`/logs?days=${days}`),
    { refreshInterval: 60_000 },
  );

  return (
    <div className="mx-auto max-w-5xl px-5 py-8 lg:px-8">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-bold text-ink">Logs and webhooks</h1>
        <button type="button" onClick={() => mutate()} className="flex items-center gap-1.5 text-sm text-ink-muted hover:text-ink">
          <RefreshCw size={14} className={isValidating ? "animate-spin" : ""} aria-hidden /> Refresh
        </button>
      </div>
      <p className="mt-1 text-sm text-ink-muted">Failures Anril has stored, from every client. Repeats are one line with a count.</p>

      <div role="group" aria-label="How far back" className="mt-5 inline-flex rounded-xl border border-border bg-white p-1">
        {RANGES.map((r) => (
          <button
            key={r.days}
            type="button"
            aria-pressed={days === r.days}
            onClick={() => setDays(r.days)}
            className={`rounded-lg px-3 py-1.5 text-sm font-medium transition-colors ${
              days === r.days ? "bg-primary-light text-primary" : "text-ink-secondary hover:text-ink"
            }`}
          >
            {r.label}
          </button>
        ))}
      </div>

      {error && (
        <p role="alert" className="mt-4 rounded-lg bg-rose-50 p-3 text-sm text-rose-700">
          Could not load the logs: {error.message}
        </p>
      )}
      {data && data.unavailable.length > 0 && (
        <p role="alert" className="mt-4 rounded-lg bg-amber-50 p-3 text-sm text-amber-700">
          Could not read: {data.unavailable.map((s) => SOURCES[s]).join(", ")}. There may be failures missing from this list.
        </p>
      )}

      {isLoading && (
        <div aria-label="Loading" className="mt-4 animate-pulse divide-y divide-border-subtle rounded-card border border-border bg-white">
          {[0, 1, 2].map((i) => (
            <div key={i} className="px-5 py-4">
              <div className="h-4 w-64 max-w-full rounded bg-surface-mid" />
              <div className="mt-2 h-3 w-40 rounded bg-surface-mid" />
            </div>
          ))}
        </div>
      )}

      {data && data.items.length === 0 && data.unavailable.length === 0 && (
        <div className="mt-4 flex flex-col items-center rounded-card border border-border bg-white px-6 py-14 text-center">
          <CheckCircle2 size={24} className="text-emerald-600" aria-hidden />
          <p className="mt-3 text-sm font-semibold text-ink">No stored failures in this time</p>
        </div>
      )}

      {data && data.items.length > 0 && (
        <ul className="mt-4 divide-y divide-border-subtle rounded-card border border-border bg-white shadow-sm">
          {data.items.map((item) => {
            const { label, badge, Icon } = LEVELS[item.level];
            return (
              <li key={[item.source, item.title, item.detail, item.tenant_id].join("|")} className="flex flex-wrap items-start gap-x-4 gap-y-2 px-5 py-4">
                <span className={`inline-flex w-20 shrink-0 items-center justify-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-semibold ${badge}`}>
                  <Icon size={11} aria-hidden /> {label}
                </span>
                <div className="min-w-0 flex-1 basis-60">
                  <p className="text-sm font-semibold text-ink">{item.title}</p>
                  <p className="mt-0.5 break-words text-sm text-ink-secondary">{item.detail}</p>
                  <p className="mt-1 text-xs text-ink-muted">{SOURCES[item.source]} · {item.business ?? "Unknown client"}</p>
                </div>
                <div className="flex shrink-0 basis-full items-baseline gap-2 text-xs text-ink-muted sm:block sm:basis-auto sm:text-right">
                  <p className="text-sm font-semibold text-ink">{item.count.toLocaleString("en-IN")} {item.count === 1 ? "time" : "times"}</p>
                  <p className="mt-0.5" title={new Date(item.last_at).toLocaleString("en-IN")}>last {relTime(item.last_at)}</p>
                </div>
              </li>
            );
          })}
        </ul>
      )}

      <p className="mt-4 text-xs leading-relaxed text-ink-muted">
        Not shown here: webhook calls Anril refused or crashed on. They are only in the server log on Render. Razorpay
        webhooks are kept for 7 days. Failed background jobs are on the Schedulers page.
      </p>
    </div>
  );
}
