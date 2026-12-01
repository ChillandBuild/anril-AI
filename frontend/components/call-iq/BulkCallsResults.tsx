"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { Loader2, PhoneCall, RotateCcw, Square } from "lucide-react";
import { cn } from "@/lib/utils";
import {
  voiceCampaigns,
  type CampaignDetail,
  type CampaignSummary,
  type VoiceCall,
  type VoiceDraft,
  type VoiceResult,
} from "@/lib/voiceCampaigns";

const POLL_MS = 5000;
const PAGE = 50;

function errText(err: unknown): string {
  return err instanceof Error ? err.message : "Something went wrong. Please try again.";
}

/** The badge next to the campaign name, plus the reason line when it was stopped early. */
export function campaignBadge(c: CampaignSummary): { label: string; cls: string; note: string | null } {
  if (c.status === "running") return { label: "Calling…", cls: "bg-primary-50 text-primary-700 border-primary-200", note: null };
  if (c.status === "done") return { label: "Finished", cls: "bg-green-50 text-green-700 border-green-200", note: null };
  if (c.status === "stopped") {
    const note = c.stop_reason === "monthly_cap" ? "Stopped: this month's call limit was reached"
      : c.stop_reason === "switched_off" ? "Stopped: Bulk Calls was switched off"
      : null;
    return { label: "Stopped", cls: "bg-amber-50 text-amber-700 border-amber-200", note };
  }
  return { label: "Not started", cls: "bg-gray-50 text-gray-600 border-gray-200", note: null };
}

const RESULT_BADGE: Record<VoiceResult, { label: string; cls: string }> = {
  interested: { label: "Interested", cls: "bg-green-50 text-green-700 border-green-200" },
  not_interested: { label: "Not interested", cls: "bg-gray-50 text-gray-600 border-gray-200" },
  no_answer: { label: "No answer", cls: "bg-amber-50 text-amber-700 border-amber-200" },
};

function callBadge(call: VoiceCall, connect: boolean): { label: string; cls: string } {
  if (connect && call.result === "interested") {
    const cls = RESULT_BADGE.interested.cls;
    if (call.connect_status === "answered") {
      const who = call.connect_caller_name?.trim();
      return { label: who ? `Interested · talked to ${who}` : "Interested · talked live", cls };
    }
    if (call.connect_status === "ringing") return { label: "Interested · ringing telecaller", cls };
    return { label: "Interested · call back", cls };
  }
  if (call.result) return RESULT_BADGE[call.result];
  const waiting = "bg-gray-50 text-gray-500 border-gray-200";
  if (call.status === "dialing") return { label: "Calling…", cls: "bg-primary-50 text-primary-700 border-primary-200" };
  if (call.status === "cancelled") return { label: "Not called", cls: waiting };
  return { label: "Waiting", cls: waiting };
}

function Pill({ label, cls }: { label: string; cls: string }) {
  return <span className={cn("shrink-0 rounded-full border px-2.5 py-0.5 font-label text-[11px] font-bold", cls)}>{label}</span>;
}

const FILTERS: { value: VoiceResult | "all"; label: string }[] = [
  { value: "all", label: "Everyone" },
  { value: "interested", label: "Interested" },
  { value: "not_interested", label: "Not interested" },
  { value: "no_answer", label: "No answer" },
];

export function BulkCallsResults({ campaignId, onNewCampaign, onCallAgain }: {
  campaignId: string;
  onNewCampaign: () => void;
  onCallAgain: (draft: VoiceDraft) => void;
}) {
  const [detail, setDetail] = useState<CampaignDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [limit, setLimit] = useState(PAGE);
  const [filter, setFilter] = useState<VoiceResult | "all">("all");
  const [busy, setBusy] = useState<"stop" | "again" | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const status = detail?.campaign.status;
  const seq = useRef(0);

  const load = useCallback(async () => {
    const my = ++seq.current;
    try {
      const d = await voiceCampaigns.get(campaignId, { limit, result: filter === "all" ? undefined : filter });
      if (my !== seq.current) return;
      setDetail(d);
      setError(null);
    } catch (err) {
      if (my !== seq.current) return;
      setError(errText(err));
    }
  }, [campaignId, limit, filter]);

  useEffect(() => {
    void load();
  }, [load]);

  // Poll while the campaign is running; the timer goes away when the status changes or we unmount.
  useEffect(() => {
    if (status !== "running") return;
    const timer = setInterval(() => { void load(); }, POLL_MS);
    return () => clearInterval(timer);
  }, [status, load]);

  async function stop() {
    setBusy("stop");
    setActionError(null);
    try {
      await voiceCampaigns.stop(campaignId);
      await load();
    } catch (err) {
      setActionError(errText(err));
    } finally {
      setBusy(null);
    }
  }

  async function callAgain() {
    setBusy("again");
    setActionError(null);
    try {
      onCallAgain(await voiceCampaigns.callNoAnswersAgain(campaignId));
    } catch (err) {
      setActionError(errText(err));
      setBusy(null);
    }
  }

  if (!detail) {
    return error ? (
      <div className="rounded-2xl border border-gray-100 bg-white p-6 shadow-sm">
        <p className="font-body text-sm text-red-600">{error}</p>
        <button type="button" onClick={() => void load()} className="mt-3 rounded-xl border border-gray-200 px-4 py-2 font-label text-sm font-semibold text-on-surface hover:bg-surface-low">
          Try again
        </button>
      </div>
    ) : (
      <div className="flex items-center gap-2 rounded-2xl border border-gray-100 bg-white p-6 font-body text-sm text-gray-500 shadow-sm">
        <Loader2 size={16} className="animate-spin" /> Loading results…
      </div>
    );
  }

  const c = detail.campaign;
  const badge = campaignBadge(c);
  const called = c.counts.interested + c.counts.not_interested + c.counts.no_answer;
  const pct = c.total_count > 0 ? Math.min(100, Math.round((called / c.total_count) * 100)) : 0;
  const running = c.status === "running";
  const finished = c.status === "done";
  const connect = c.on_interested === "connect";
  const tiles: (readonly [string, number, string])[] = [
    ["Interested", c.counts.interested, "text-green-700"],
    ...(connect ? [["Talked live", Math.min(c.counts.talked_live ?? 0, c.counts.interested), "text-green-700"] as const] : []),
    ["Not interested", c.counts.not_interested, "text-on-surface"],
    ["No answer", c.counts.no_answer, "text-amber-700"],
  ];

  return (
    <div className="rounded-2xl border border-gray-100 bg-white p-4 shadow-sm md:p-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 flex-wrap items-center gap-2.5">
          <h2 className="truncate font-headline text-lg font-bold text-on-surface">{c.name}</h2>
          <Pill label={badge.label} cls={badge.cls} />
        </div>
        {running && (
          <button
            type="button"
            onClick={() => void stop()}
            disabled={busy !== null}
            className="inline-flex items-center gap-2 rounded-xl border border-red-200 px-4 py-2 font-label text-sm font-semibold text-red-600 hover:bg-red-50 disabled:opacity-50"
          >
            {busy === "stop" ? <Loader2 size={14} className="animate-spin" /> : <Square size={13} />}
            Stop calling
          </button>
        )}
      </div>
      {badge.note && <p className="mt-2 font-body text-sm text-gray-600">{badge.note}</p>}

      <div className={cn("mt-5 grid gap-3", connect ? "grid-cols-2 sm:grid-cols-4" : "grid-cols-3")}>
        {tiles.map(([label, n, tone]) => (
          <div key={label} className="rounded-xl bg-surface-low px-4 py-3">
            <p className={cn("font-headline text-2xl font-bold", tone)}>{n}</p>
            <p className="font-body text-xs text-gray-500">{label}</p>
          </div>
        ))}
      </div>

      {running && (
        <div className="mt-4">
          <p className="font-body text-sm text-gray-600">{called} of {c.total_count} called</p>
          <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-gray-100">
            <div className="h-full rounded-full bg-primary transition-all" style={{ width: `${pct}%` }} />
          </div>
        </div>
      )}

      {finished && connect && c.counts.interested > 0 && (() => {
        const talked = Math.min(c.counts.talked_live ?? 0, c.counts.interested);
        const rest = c.counts.interested - talked;
        return (
          <p className="mt-4 font-body text-sm text-gray-700">
            {talked > 0 && `${talked} ${talked === 1 ? "person" : "people"} talked to a telecaller on the call. `}
            {rest > 0 && `${talked > 0 ? "The other " : "The "}${rest} interested ${rest === 1 ? "person is" : "people are"} in your telecallers' call-back list.`}
          </p>
        );
      })()}
      {finished && !connect && c.counts.interested > 0 && (
        <p className="mt-4 font-body text-sm text-gray-700">
          The {c.counts.interested} interested {c.counts.interested === 1 ? "person is" : "people are"} now in your telecallers&apos; call-back list.
        </p>
      )}

      {!running && (
        <div className="mt-4 flex flex-wrap items-center gap-3">
          <button type="button" onClick={onNewCampaign} disabled={busy !== null} className="inline-flex items-center gap-2 rounded-xl bg-primary px-5 py-2.5 font-label text-sm font-semibold text-white hover:bg-primary/90 disabled:opacity-50">
            <PhoneCall size={14} /> New campaign
          </button>
          {finished && c.counts.no_answer > 0 && (
            <button type="button" onClick={() => void callAgain()} disabled={busy !== null} className="inline-flex items-center gap-2 rounded-xl border border-gray-200 px-5 py-2.5 font-label text-sm font-semibold text-on-surface hover:bg-surface-low disabled:opacity-50">
              {busy === "again" ? <Loader2 size={14} className="animate-spin" /> : <RotateCcw size={14} />}
              Call the {c.counts.no_answer} again
            </button>
          )}
        </div>
      )}
      {actionError && <p className="mt-3 font-body text-sm text-red-600">{actionError}</p>}
      {error && <p className="mt-3 font-body text-sm text-red-600">{error}</p>}

      <div className="mt-6 flex flex-wrap gap-2">
        {FILTERS.map((f) => (
          <button
            key={f.value}
            type="button"
            onClick={() => { setFilter(f.value); setLimit(PAGE); }}
            className={cn(
              "rounded-full border px-3 py-1 font-label text-xs font-semibold transition-colors",
              filter === f.value ? "border-primary-200 bg-primary-50 text-primary-700" : "border-gray-200 text-gray-600 hover:bg-surface-low",
            )}
          >
            {f.label}
          </button>
        ))}
      </div>

      {detail.calls.length === 0 ? (
        <p className="mt-4 font-body text-sm text-gray-500">No one to show here yet.</p>
      ) : (
        <ul className="mt-3 divide-y divide-gray-100 rounded-xl border border-gray-100">
          {detail.calls.map((call) => {
            const b = callBadge(call, connect);
            return (
              <li key={call.id} className="flex items-center justify-between gap-3 px-4 py-2.5">
                <div className="min-w-0">
                  <p className="truncate font-body text-sm font-medium text-on-surface">{call.name || call.phone}</p>
                  {call.name && <p className="font-body text-xs text-gray-500">{call.phone}</p>}
                </div>
                <Pill label={b.label} cls={b.cls} />
              </li>
            );
          })}
        </ul>
      )}
      {detail.total_calls > detail.calls.length && (
        <button type="button" onClick={() => setLimit((n) => n + PAGE)} className="mt-3 font-label text-sm font-semibold text-primary hover:underline">
          Show more ({detail.total_calls - detail.calls.length} left)
        </button>
      )}
    </div>
  );
}

/** The "Past campaigns" list; picking one opens its results. */
export function BulkCallsPast({ onOpen }: { onOpen: (id: string) => void }) {
  const [rows, setRows] = useState<CampaignSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    voiceCampaigns.list()
      .then((r) => { if (!cancelled) setRows(r.campaigns); })
      .catch((err) => { if (!cancelled) setError(errText(err)); });
    return () => { cancelled = true; };
  }, []);

  if (error) return <p className="mt-3 font-body text-sm text-red-600">{error}</p>;
  if (!rows) return <p className="mt-3 flex items-center gap-2 font-body text-sm text-gray-500"><Loader2 size={14} className="animate-spin" /> Loading…</p>;
  if (rows.length === 0) return <p className="mt-3 font-body text-sm text-gray-500">No campaigns yet.</p>;
  return (
    <ul className="mt-3 divide-y divide-gray-100 rounded-xl border border-gray-100 bg-white">
      {rows.map((r) => {
        const b = campaignBadge(r);
        return (
          <li key={r.id}>
            <button type="button" onClick={() => onOpen(r.id)} className="flex w-full items-center justify-between gap-3 px-4 py-3 text-left hover:bg-surface-low">
              <div className="min-w-0">
                <p className="truncate font-body text-sm font-medium text-on-surface">{r.name}</p>
                <p className="font-body text-xs text-gray-500">
                  {new Date(r.created_at).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" })}
                  {" · "}{r.counts.interested} interested of {r.total_count}
                </p>
              </div>
              <Pill label={b.label} cls={b.cls} />
            </button>
          </li>
        );
      })}
    </ul>
  );
}
