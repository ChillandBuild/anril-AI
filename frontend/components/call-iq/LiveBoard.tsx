"use client";

import { useMemo, useState } from "react";
import { AlertTriangle, RefreshCw } from "lucide-react";
import { AiraLoader } from "@/components/AiraLoader";
import { cn } from "@/lib/utils";
import { useAuthRole } from "@/app/dashboard/contexts/AuthRoleContext";
import {
  CONNECT_SAFE_PCT, LIVE_REFRESH_MS, canMoveLeads, countByState, getLive, minutesText, sinceText, sortLive, stateLabel,
  type LiveIdlePerson, type LivePerson, type LiveResponse, type LiveState, type LiveStats,
} from "@/lib/callIqApi";
import { Card, ErrorBox, Stat } from "./CallIqShell";
import { LeadsToCall } from "./LeadsToCall";
import { CallbacksDue, WaitingHotLeads } from "./LiveLists";
import { MoveLeadsSheet } from "./MoveLeadsSheet";
import {
  connectTone, connectedText, idleBannerText, notLoggedInToday, pastTimeText, providerLabel, talkTime, vsLabel, waitText,
} from "./liveLogic";
import { useCallIqData } from "./useCallIqData";

const STATE_STYLE: Record<LiveState, { chip: string; dot: string }> = {
  on_call: { chip: "bg-emerald-50 text-emerald-800 ring-emerald-200", dot: "bg-emerald-600" },
  idle: { chip: "bg-sky-50 text-sky-900 ring-sky-200", dot: "bg-sky-600" },
  on_break: { chip: "bg-amber-50 text-amber-900 ring-amber-200", dot: "bg-amber-600" },
  off: { chip: "bg-slate-100 text-slate-700 ring-slate-200", dot: "bg-slate-500" },
};

const SUMMARY: { state: LiveState; label: string }[] = [
  { state: "on_call", label: "On a call" },
  { state: "idle", label: "Free" },
  { state: "on_break", label: "On a break" },
  { state: "off", label: "Not logged in" },
];

function StateChip({ state }: { state: LiveState }) {
  const style = STATE_STYLE[state] ?? STATE_STYLE.off;
  return (
    <span className={cn("inline-flex shrink-0 items-center gap-1.5 rounded-full px-2.5 py-1 font-label text-xs font-bold ring-1", style.chip)}>
      <span aria-hidden className={cn("h-2 w-2 rounded-full", style.dot)} />
      {stateLabel(state)}
    </span>
  );
}

function ProviderChip({ provider }: { provider: LivePerson["provider"] }) {
  const label = providerLabel(provider);
  if (!label) return null;
  return (
    <span className="inline-flex shrink-0 rounded-full bg-slate-100 px-2 py-0.5 font-label text-[11px] font-bold text-slate-700 ring-1 ring-slate-200">
      {label}
    </span>
  );
}

/** "On a call with Ravi" line, name only. */
function onCallWith(person: LivePerson): string {
  if (person.state !== "on_call" || !person.on_call_lead) return "";
  return `with ${person.on_call_lead.name || "a customer"}`;
}

function StatCards({ stats }: { stats: LiveStats }) {
  const tone = connectTone(stats.connected_pct);
  const late = pastTimeText(stats.callbacks_late);
  return (
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
      <Card><Stat label="Calls today" value={stats.calls_today} hint={vsLabel(stats.calls_today, stats.calls_yesterday)} /></Card>
      <Card className={tone === "amber" && stats.calls_today > 0 ? "ring-amber-300" : undefined}>
        <Stat
          label="Connected"
          value={`${stats.connected} · ${stats.connected_pct}%`}
          hint={`safe is above ${CONNECT_SAFE_PCT}%`}
          hintClassName={tone === "amber" && stats.calls_today > 0 ? "font-bold text-amber-800" : undefined}
        />
      </Card>
      <Card>
        <Stat label="Interested / booked" value={`${stats.interested} · ${stats.visits_today === 1 ? "1 visit" : `${stats.visits_today} visits`}`} />
      </Card>
      <Card>
        <Stat label="Callbacks due now" value={stats.callbacks_due} hint={late || undefined} hintClassName={late ? "font-bold text-red-700" : undefined} />
      </Card>
      <Card className="col-span-2 lg:col-span-1">
        <Stat label="Hot leads not called" value={stats.hot_waiting} hint={waitText(stats.oldest_wait_minutes) || undefined} />
      </Card>
    </div>
  );
}

function IdleBanner({ person, canMove, onMove }: { person: LiveIdlePerson; canMove: boolean; onMove: () => void }) {
  return (
    <div role="status" className="flex flex-wrap items-center justify-between gap-3 rounded-xl bg-amber-50 p-4 ring-1 ring-amber-200">
      <p className="flex min-w-0 items-start gap-2 font-label text-sm font-bold text-amber-900">
        <AlertTriangle size={16} aria-hidden className="mt-0.5 shrink-0" />
        <span className="min-w-0 break-words">{idleBannerText(person.name, person.open_leads)}</span>
      </p>
      {canMove ? (
        <button type="button" onClick={onMove} className="inline-flex min-h-10 shrink-0 items-center rounded-lg bg-amber-600 px-3 font-label text-sm font-bold text-white hover:bg-amber-700">
          Move leads
        </button>
      ) : null}
    </div>
  );
}

function PersonCard({ person, now }: { person: LivePerson; now: Date }) {
  const since = sinceText(person, now);
  const withLead = onCallWith(person);
  return (
    <Card>
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 items-center gap-2">
          <h2 className="min-w-0 truncate font-display text-base font-bold text-primary">{person.name}</h2>
          <ProviderChip provider={person.provider} />
        </div>
        <StateChip state={person.state} />
      </div>
      {since || withLead ? (
        <p className="mt-1 truncate font-label text-xs text-ink-secondary">{[withLead, since].filter(Boolean).join(" · ")}</p>
      ) : null}
      <div className="mt-4 grid grid-cols-2 gap-3">
        <Stat label="Calls today" value={person.calls_today} />
        <Stat label="Connected" value={connectedText(person.connected, person.calls_today)} />
        <Stat label="Talk time" value={talkTime(person.talk_seconds)} />
        <Stat label="Break today" value={minutesText(person.break_minutes_today)} />
      </div>
    </Card>
  );
}

function PeopleTable({ people, now }: { people: LivePerson[]; now: Date }) {
  return (
    <Card className="overflow-x-auto p-0">
      <table className="w-full min-w-[720px] text-left font-label text-sm">
        <thead className="border-b border-black/5 text-xs font-bold uppercase tracking-wide text-ink-secondary">
          <tr>
            <th scope="col" className="px-4 py-3">Name</th>
            <th scope="col" className="px-3 py-3">Right now</th>
            <th scope="col" className="px-3 py-3 text-right">Calls</th>
            <th scope="col" className="px-3 py-3 text-right">Connected</th>
            <th scope="col" className="px-3 py-3 text-right">Talk time</th>
            <th scope="col" className="px-4 py-3 text-right">Break</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-black/5">
          {people.map((p) => {
            const detail = [onCallWith(p), sinceText(p, now)].filter(Boolean).join(" · ");
            return (
              <tr key={p.caller_id}>
                <td className="max-w-[220px] px-4 py-2.5">
                  <div className="flex min-w-0 items-center gap-2">
                    <span className="min-w-0 truncate font-bold text-primary">{p.name}</span>
                    <ProviderChip provider={p.provider} />
                  </div>
                </td>
                <td className="max-w-[280px] px-3 py-2.5">
                  <div className="flex min-w-0 items-center gap-2">
                    <StateChip state={p.state} />
                    {detail ? <span className="min-w-0 truncate text-xs text-ink-secondary">{detail}</span> : null}
                  </div>
                </td>
                <td className="px-3 py-2.5 text-right">{p.calls_today}</td>
                <td className="px-3 py-2.5 text-right">{connectedText(p.connected, p.calls_today)}</td>
                <td className="px-3 py-2.5 text-right">{talkTime(p.talk_seconds)}</td>
                <td className="px-4 py-2.5 text-right">{minutesText(p.break_minutes_today)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </Card>
  );
}

function clock(iso: string | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", hour: "numeric", minute: "2-digit", second: "2-digit", hour12: true }).format(d).toUpperCase();
}

export function LiveBoard() {
  const { data, err, loading, reload } = useCallIqData<LiveResponse>(getLive, "live", true, LIVE_REFRESH_MS);
  const { role, permissions } = useAuthRole();
  // Re-render each minute is not needed: every refresh brings a new "now" with the data.
  const [now] = useState(() => new Date());
  const [moving, setMoving] = useState<LiveIdlePerson | null>(null);
  const [listsKey, setListsKey] = useState(0);
  const people = useMemo(() => sortLive(data?.callers ?? []), [data]);
  const counts = useMemo(() => countByState(people), [people]);
  const shownNow = data?.as_of ? new Date(data.as_of) : now;
  const canMove = canMoveLeads(role, permissions);

  if (loading && !data) return <AiraLoader inline className="min-h-40" />;
  if (err && !data) return <ErrorBox message={err} onRetry={reload} />;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap gap-2" aria-label="How many people are in each state">
          {SUMMARY.map((s) => (
            <span key={s.state} className={cn("inline-flex items-center gap-1.5 rounded-full px-3 py-1.5 font-label text-sm font-bold ring-1", STATE_STYLE[s.state].chip)}>
              {counts[s.state]} {s.label.toLowerCase()}
            </span>
          ))}
        </div>
        <button type="button" onClick={reload} className="inline-flex min-h-10 items-center gap-2 rounded-lg px-3 font-label text-sm font-bold text-ink-secondary hover:bg-black/5">
          <RefreshCw size={14} aria-hidden /> Updated {clock(data?.as_of) || "just now"}
        </button>
      </div>
      {data?.stats ? <StatCards stats={data.stats} /> : null}
      {(data?.idle_with_leads ?? []).filter((p) => notLoggedInToday(p.since, shownNow)).map((p) => (
        <IdleBanner key={p.caller_id} person={p} canMove={canMove} onMove={() => setMoving(p)} />
      ))}
      {people.length === 0 ? (
        <Card><p className="font-label text-sm text-ink-secondary">No telecallers to show yet. Add them under Team.</p></Card>
      ) : (
        <>
          <div className="hidden lg:block"><PeopleTable people={people} now={shownNow} /></div>
          <div className="grid gap-3 sm:grid-cols-2 lg:hidden">
            {people.map((p) => <PersonCard key={p.caller_id} person={p} now={shownNow} />)}
          </div>
        </>
      )}
      <div className="grid gap-3 lg:grid-cols-2">
        <CallbacksDue rows={data?.callbacks_due ?? []} now={shownNow} />
        <WaitingHotLeads total={data?.waiting?.total ?? 0} rows={data?.waiting?.rows ?? []} />
        <LeadsToCall people={people} canGive={canMove} refreshKey={listsKey} onGiven={reload} />
      </div>
      <p className="font-label text-xs text-ink-secondary">This page refreshes by itself every 20 seconds.</p>
      {moving ? <MoveLeadsSheet from={moving} people={people} onClose={() => setMoving(null)}
        onMoved={() => { reload(); setListsKey((k) => k + 1); }} /> : null}
    </div>
  );
}
