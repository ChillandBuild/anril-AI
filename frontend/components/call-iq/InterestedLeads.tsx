"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { AiraLoader } from "@/components/AiraLoader";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";
import { voiceCampaigns, type InterestedItem, type InterestedList } from "@/lib/voiceCampaigns";
import { ErrorBox } from "./CallIqShell";
import { InterestedCard, minsText, minutesSince, type InterestedTab } from "./InterestedCard";

const POLL_MS = 30_000;

/** The waiting count, polled every 30 s while `enabled`. Null until the first answer, and on any error. */
export function useInterestedCount(enabled: boolean): number | null {
  const [count, setCount] = useState<number | null>(null);
  useEffect(() => {
    if (!enabled) return;
    let alive = true;
    const load = () => {
      voiceCampaigns.interestedCount().then((r) => { if (alive) setCount(r.waiting); }).catch(() => {});
    };
    load();
    const timer = setInterval(load, POLL_MS);
    return () => { alive = false; clearInterval(timer); };
  }, [enabled]);
  return enabled ? count : null;
}

const TABS: { key: InterestedTab; label: string; hint: string; empty: string }[] = [
  {
    key: "waiting",
    label: "Waiting",
    hint: "Oldest first. Tap Take: the first person to tap gets it. The full number shows once it is yours.",
    empty: "Nobody is waiting. When someone presses 1 on a bulk call, they show up here.",
  },
  {
    key: "mine",
    label: "Mine",
    hint: "Call these now. If you have not called within 15 minutes, others can take over.",
    empty: "Nothing is yours right now. Take someone from Waiting.",
  },
  {
    key: "others",
    label: "Taken by others",
    hint: "Locked for 15 minutes after someone takes it. After that, anyone can take over if it has not been called.",
    empty: "Nobody else is holding anyone right now.",
  },
  {
    key: "done_today",
    label: "Done today",
    hint: "Finished today, by anyone.",
    empty: "Nobody has been finished today yet.",
  },
];

/** People who pressed 1 on a bulk call: take one, then call from the Dialer. */
export function InterestedLeads() {
  const [data, setData] = useState<InterestedList | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<InterestedTab>("waiting");
  const [nowMs, setNowMs] = useState(() => Date.now());
  const [busyJob, setBusyJob] = useState<string | null>(null);
  const alive = useRef(true);

  const load = useCallback(async () => {
    try {
      const next = await voiceCampaigns.interested();
      if (!alive.current) return;
      setData(next);
      setError(null);
      setNowMs(Date.now());
    } catch (err) {
      if (alive.current) setError(err instanceof Error ? err.message : "Something went wrong. Please try again.");
    }
  }, []);

  useEffect(() => {
    alive.current = true;
    void load();
    const timer = setInterval(() => { void load(); }, POLL_MS);
    return () => { alive.current = false; clearInterval(timer); };
  }, [load]);

  async function take(item: InterestedItem) {
    setBusyJob(item.job_id);
    try {
      await api.leads.takeover(item.lead_id);
      toast.success(`${item.name || "They"} are yours now. Tap Call when you are ready.`);
      setTab("mine");
    } catch (err) {
      // A 409 means someone else got there first: show the server's words.
      toast.error(err instanceof Error ? err.message : "Could not take this one. Please try again.");
    } finally {
      setBusyJob(null);
      await load();
    }
  }

  if (!data) {
    return error ? <ErrorBox message={error} onRetry={() => void load()} /> : <AiraLoader inline className="min-h-40" />;
  }

  const waiting = data.waiting;
  const oldest = waiting.reduce((max, w) => Math.max(max, minutesSince(w.pressed_one_at, nowMs)), 0);
  const current = TABS.find((t) => t.key === tab) ?? TABS[0];
  const rows = data[current.key];

  return (
    <div className="space-y-3">
      {error && <ErrorBox message={error} onRetry={() => void load()} />}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-2xl border border-gray-100 bg-white px-4 py-3.5 shadow-sm">
        <span className="font-headline text-3xl font-extrabold leading-none text-on-surface">{waiting.length}</span>
        <span className="font-body text-sm text-on-surface-muted">
          {waiting.length === 1 ? "person pressed 1 and is waiting" : "people pressed 1 and are waiting"} for a call
          {data.mine.length > 0 && ` · ${data.mine.length} ${data.mine.length === 1 ? "is" : "are"} yours`}
        </span>
        {waiting.length > 0 && (
          <span className="ml-auto rounded-full bg-red-50 px-2.5 py-1 font-body text-xs font-bold text-red-700">Oldest waiting {minsText(oldest)}</span>
        )}
      </div>
      <div role="tablist" aria-label="Who pressed 1" className="flex gap-1 overflow-x-auto rounded-xl border border-gray-100 bg-white p-1">
        {TABS.map((t) => (
          <button
            key={t.key}
            type="button"
            role="tab"
            aria-selected={tab === t.key}
            onClick={() => setTab(t.key)}
            className={cn(
              "min-h-10 shrink-0 rounded-lg px-3 font-label text-sm font-bold",
              tab === t.key ? "bg-primary-light text-primary-900" : "text-on-surface-muted hover:bg-gray-50",
            )}
          >
            {t.label}<span className="ml-1.5 font-extrabold">{data[t.key].length}</span>
          </button>
        ))}
      </div>
      <p className="font-body text-xs text-on-surface-muted">{current.hint}</p>
      {data.truncated && <p className="font-body text-xs text-amber-800">Showing the first 200 people in each list.</p>}
      {rows.length === 0 ? (
        <p className="rounded-2xl border border-dashed border-gray-200 bg-white px-4 py-10 text-center font-body text-sm text-on-surface-muted">{current.empty}</p>
      ) : (
        <ul className="space-y-2.5">
          {rows.map((item) => (
            <InterestedCard key={item.job_id} item={item} tab={tab} nowMs={nowMs} busy={busyJob === item.job_id} onTake={(i) => void take(i)} />
          ))}
        </ul>
      )}
    </div>
  );
}
