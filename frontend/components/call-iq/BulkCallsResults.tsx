"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { Copy, Layers, Loader2, PhoneCall, Plus, RotateCcw, Search, Square, X } from "lucide-react";
import { Select } from "@/components/ui/Select";
import { cn, formatDate } from "@/lib/utils";
import { useAuthRole } from "@/app/dashboard/contexts/AuthRoleContext";
import { istDateTime, type CsvColumn } from "@/components/chats/exportCsv";
import { phoneCell } from "@/lib/csvPhone";
import {
  rupeesText,
  voiceCampaigns,
  waitingText,
  type CampaignDetail,
  type CampaignSummary,
  type VoiceCall,
  type VoiceResult,
} from "@/lib/voiceCampaigns";
import { AI_PAUSED_TEXT, stopReasonNote } from "@/lib/voiceCampaignsAi";
import { batchLabel, batchLine, batchShort } from "@/lib/voiceCampaignsCopy";
import { AiCallDetails, AiMeterTiles, AiPausedBanner } from "./BulkCallsAiResults";
import { secondaryBtn } from "./BulkCallsSteps";
import { useCampaignAction } from "./useCampaignAction";
import { BulkCallsCallAgain } from "./BulkCallsCallAgain";
import { pageInfo } from "@/lib/bulkCallsActions";
import { CampaignTitle, DownloadResults, RemoveFromQueue, ScheduledLine } from "./BulkCallsEdit";
import { useCanManageBulkCalls, useDebounced } from "./bulkCallsHooks";

const POLL_MS = 5000;
const PAGE = 50;

function errText(err: unknown): string {
  return err instanceof Error ? err.message : "Something went wrong. Please try again.";
}

/** The badge next to the campaign name, plus the reason line when it was stopped early. */
export function campaignBadge(c: CampaignSummary): { label: string; cls: string; note: string | null } {
  if (c.status === "scheduled") return { label: "Scheduled", cls: "bg-primary-50 text-primary-700 border-primary-200", note: null };
  if (c.status === "running") {
    if (c.stop_reason === "ai_paused") return { label: "Calling…", cls: "bg-primary-50 text-primary-700 border-primary-200", note: AI_PAUSED_TEXT };
    if (c.waiting) return { ...waitingText(c.waiting), cls: "bg-amber-50 text-amber-700 border-amber-200" };
    return { label: "Calling…", cls: "bg-primary-50 text-primary-700 border-primary-200", note: null };
  }
  if (c.status === "done") return { label: "Finished", cls: "bg-green-50 text-green-700 border-green-200", note: null };
  if (c.status === "stopped") {
    const note = c.stop_reason === "monthly_cap" ? "Stopped: this month's call limit was reached"
      : c.stop_reason === "switched_off" ? "Stopped: Bulk Calls was switched off"
      : stopReasonNote(c.stop_reason);
    return { label: "Stopped", cls: "bg-amber-50 text-amber-700 border-amber-200", note };
  }
  return { label: "Not started", cls: "bg-gray-50 text-gray-600 border-gray-200", note: null };
}

const RESULT_BADGE: Record<VoiceResult, { label: string; cls: string }> = {
  interested: { label: "Interested", cls: "bg-green-50 text-green-700 border-green-200" },
  not_interested: { label: "Not interested", cls: "bg-gray-50 text-gray-600 border-gray-200" },
  no_answer: { label: "No answer", cls: "bg-amber-50 text-amber-700 border-amber-200" },
};

/** "Ringing now" or "Talking now" while the call is on the line; null otherwise. */
function liveLabel(call: VoiceCall): string | null {
  if (call.status !== "dialing") return null;
  if (call.live_status === "ringing") return "Ringing now";
  if (call.live_status === "answered") return "Talking now";
  return null;
}

const LIVE_CLS = "bg-primary-50 text-primary-700 border-primary-200";

/** "city: Madurai · amount: 1,200", or null when the person has no extra columns. */
function valuesLine(call: VoiceCall): string | null {
  const entries = Object.entries(call.contact_values ?? {}).filter(([, v]) => v);
  return entries.length ? entries.map(([k, v]) => `${k.replace(/_/g, " ")}: ${v}`).join(" · ") : null;
}

/** The key they pressed, when it is not 1 (a press of 1 already shows as Interested). */
function pressedLine(call: VoiceCall): string | null {
  const d = call.digits?.trim();
  return d && d !== "1" ? `pressed ${d}` : null;
}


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
  if (call.status === "dialing") return { label: liveLabel(call) ?? "Calling…", cls: LIVE_CLS };
  if (call.status === "cancelled") return { label: call.hangup_reason === "removed" ? "Removed" : "Not called", cls: waiting };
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

/** The download's columns, in the words the screen uses. */
function csvColumns(connect: boolean): CsvColumn<VoiceCall>[] {
  return [
    { header: "Name", value: (c) => c.name },
    { header: "Phone", value: (c) => phoneCell(c.phone) },
    { header: "Result", value: (c) => callBadge(c, connect).label },
    { header: "Key pressed", value: (c) => c.digits },
    { header: "Call ended (India time)", value: (c) => istDateTime(c.ended_at) },
    { header: "Details", value: (c) => valuesLine(c) },
    { header: "AI note", value: (c) => c.ai_note },
  ];
}

export function BulkCallsResults({ campaignId, initialBatch, onNewCampaign, onAllCampaigns, callingHours, onAddNumbers, onCopy }: {
  campaignId: string;
  /** The list to show first: the one just added with "+ Add numbers". */
  initialBatch?: string | null;
  onNewCampaign: () => void;
  onAllCampaigns: () => void;
  /** "+ Add numbers": more people for this campaign, in this same results list. */
  onAddNumbers: (c: CampaignSummary) => void;
  /** "Copy settings into a new campaign": the wizard, filled from this one. */
  onCopy: (c: CampaignSummary) => void;
  /** The business's calling hours, shown under "Call again" when a later time is picked. */
  callingHours: string;
}) {
  const [detail, setDetail] = useState<CampaignDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [offset, setOffset] = useState(0);
  const [filter, setFilter] = useState<VoiceResult | "all">("all");
  const [batch, setBatch] = useState<string>(initialBatch ?? "all");
  const [againOpen, setAgainOpen] = useState(false);
  const [search, setSearch] = useState("");
  const query = useDebounced(search.trim());
  const canManage = useCanManageBulkCalls();
  const isOwner = useAuthRole().role === "owner";
  const status = detail?.campaign.status;
  const seq = useRef(0);

  const load = useCallback(async () => {
    const my = ++seq.current;
    try {
      const d = await voiceCampaigns.get(campaignId, {
        limit: PAGE,
        offset,
        result: filter === "all" ? undefined : filter,
        batch: batch === "all" ? undefined : batch,
        search: query || undefined,
      });
      if (my !== seq.current) return;
      // The list got shorter under us (a filter, or people moving out of it): show its last page.
      if (d.calls.length === 0 && offset > 0 && d.total_calls > 0) {
        setOffset(Math.floor((d.total_calls - 1) / PAGE) * PAGE);
        return;
      }
      setDetail(d);
      setError(null);
    } catch (err) {
      if (my !== seq.current) return;
      setError(errText(err));
    }
  }, [campaignId, offset, filter, batch, query]);

  useEffect(() => {
    void load();
  }, [load]);

  // Poll while the campaign is running or waiting to start; the timer goes away when the status changes or we unmount.
  useEffect(() => {
    if (status !== "running" && status !== "scheduled") return;
    const timer = setInterval(() => { void load(); }, POLL_MS);
    return () => clearInterval(timer);
  }, [status, load]);

  const action = useCampaignAction(load);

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
  const scheduled = c.status === "scheduled";
  const finished = c.status === "done";
  const ended = finished || c.status === "stopped";
  const page = pageInfo(offset, detail.calls.length, detail.total_calls);
  const connect = c.on_interested === "connect";
  const batches = detail.batches ?? [];
  const batchById = new Map(batches.map((b) => [b.id, b]));
  const picked = batch === "all" ? null : batchById.get(batch) ?? null;
  // One list picked: its own counts and cost. "Talked live" is only counted for the whole campaign.
  const shown = picked ? { ...picked.counts, cost_inr: picked.cost_inr } : { ...c.counts, cost_inr: c.cost_inr };
  const talkedTile = connect && !picked;
  const tiles: (readonly [string, string, string])[] = [
    ["Interested", String(shown.interested), "text-green-700"],
    ...(talkedTile ? [["Talked live", String(Math.min(c.counts.talked_live ?? 0, c.counts.interested)), "text-green-700"] as const] : []),
    ["Not interested", String(shown.not_interested), "text-on-surface"],
    ["No answer", String(shown.no_answer), "text-amber-700"],
    ["Cost", rupeesText(shown.cost_inr), "text-on-surface"],
  ];

  return (
    <div className="rounded-2xl border border-gray-100 bg-white p-4 shadow-sm md:p-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 flex-wrap items-center gap-2.5">
          <CampaignTitle c={c} canManage={canManage} onSaved={load} />
          <Pill label={badge.label} cls={badge.cls} />
        </div>
        {canManage && c.status === "draft" && (
          <div className="flex items-center gap-2">
            <button type="button" onClick={() => action.ask("start", c)} disabled={action.busyId !== null} className="inline-flex items-center gap-2 rounded-xl bg-primary px-4 py-2 font-label text-sm font-semibold text-white hover:bg-primary/90 disabled:opacity-50">Start calling</button>
            <button type="button" onClick={() => action.ask("discard", c)} disabled={action.busyId !== null} className={secondaryBtn}>Discard</button>
          </div>
        )}
        {canManage && (running || scheduled) && (
          <button
            type="button"
            onClick={() => action.ask(scheduled ? "cancel" : "stop", c)}
            disabled={action.busyId !== null}
            className="inline-flex items-center gap-2 rounded-xl border border-red-200 px-4 py-2 font-label text-sm font-semibold text-red-600 hover:bg-red-50 disabled:opacity-50"
          >
            {action.busyId ? <Loader2 size={14} className="animate-spin" /> : scheduled ? <X size={14} /> : <Square size={13} />}
            {scheduled ? "Cancel" : "Stop calling"}
          </button>
        )}
      </div>
      {badge.note && !(running && c.stop_reason === "ai_paused") && <p className="mt-2 font-body text-sm text-gray-600">{badge.note}</p>}
      {running && c.stop_reason === "ai_paused" && <AiPausedBanner />}
      {scheduled && <ScheduledLine c={c} canManage={canManage} onSaved={load} />}

      {(c.on_interested === "callback" || connect) && (
        <p className="mt-2 font-body text-sm text-gray-600">
          Pressed-1 people: {c.interested_assign === "auto" ? "Given to a free telecaller" : "Shared list"}
        </p>
      )}

      {batches.length >= 2 && (
        <div className="mt-5">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-label text-sm font-semibold text-on-surface">Added</span>
            <div className="min-w-0 flex-1 sm:max-w-md">
              <Select
                aria-label="Added"
                value={batch}
                onChange={(v) => { setBatch(v); setOffset(0); }}
                options={[
                  { value: "all", label: `All batches (${c.total_count.toLocaleString("en-IN")} people)` },
                  ...batches.map((b) => ({ value: b.id, label: `${batchLabel(b)} · ${b.added_count.toLocaleString("en-IN")} people` })),
                ]}
              />
            </div>
          </div>
          {picked && <p className="mt-2 font-body text-sm text-gray-600">{batchLine(picked)}</p>}
        </div>
      )}

      <div className={cn("mt-5 grid gap-3 grid-cols-2", talkedTile ? "sm:grid-cols-5" : "sm:grid-cols-4")}>
        {tiles.map(([label, n, tone]) => (
          <div key={label} className="rounded-xl bg-surface-low px-4 py-3">
            <p className={cn("font-headline text-2xl font-bold", tone)}>{n}</p>
            <p className="font-body text-xs text-gray-500">{label}</p>
          </div>
        ))}
      </div>

      {detail.ai_meter && <AiMeterTiles meter={detail.ai_meter} />}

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

      <div className="mt-4 flex flex-wrap items-center gap-3">
        {canManage && !running && (
          <button type="button" onClick={onNewCampaign} className="inline-flex items-center gap-2 rounded-xl bg-primary px-5 py-2.5 font-label text-sm font-semibold text-white hover:bg-primary/90 disabled:opacity-50">
            <PhoneCall size={14} /> New campaign
          </button>
        )}
        <button type="button" onClick={onAllCampaigns} className={secondaryBtn}>
          <Layers size={14} /> All campaigns
        </button>
        {canManage && c.status !== "draft" && (
          <button type="button" onClick={() => onAddNumbers(c)} className={secondaryBtn}>
            <Plus size={14} /> Add numbers
          </button>
        )}
        {canManage && c.status !== "draft" && (
          <button type="button" onClick={() => onCopy(c)} className={secondaryBtn}>
            <Copy size={14} /> Copy settings into a new campaign
          </button>
        )}
        {canManage && ended && c.total_count > 0 && (
          <button type="button" onClick={() => setAgainOpen((o) => !o)} aria-expanded={againOpen} className={secondaryBtn}>
            <RotateCcw size={14} /> Call again
          </button>
        )}
      </div>
      {canManage && againOpen && ended && (
        <div className="mt-3">
          <BulkCallsCallAgain
            campaignId={c.id}
            callingHours={callingHours}
            onClose={() => setAgainOpen(false)}
            onDone={() => { setAgainOpen(false); setBatch("all"); setOffset(0); void load(); }}
          />
        </div>
      )}
      {action.error && <p role="alert" className="mt-3 font-body text-sm text-red-600">{action.error}</p>}
      {action.modal}
      {error && <p className="mt-3 font-body text-sm text-red-600">{error}</p>}

      {(c.total_count > 5 || search !== "") && (
        <label className="mt-6 flex items-center gap-2 rounded-xl border border-gray-200 px-3 py-2">
          <Search size={14} className="shrink-0 text-gray-400" />
          <input type="search" aria-label="Search by name or number" placeholder="Search by name or number" value={search} maxLength={60} onChange={(e) => { setSearch(e.target.value); setOffset(0); }} className="min-w-0 flex-1 bg-transparent font-body text-sm text-on-surface outline-none" />
        </label>
      )}

      <div className="mt-3 flex flex-wrap items-center gap-2">
        {FILTERS.map((f) => (
          <button
            key={f.value}
            type="button"
            onClick={() => { setFilter(f.value); setOffset(0); }}
            className={cn(
              "rounded-full border px-3 py-1 font-label text-xs font-semibold transition-colors",
              filter === f.value ? "border-primary-200 bg-primary-50 text-primary-700" : "border-gray-200 text-gray-600 hover:bg-surface-low",
            )}
          >
            {f.label}
          </button>
        ))}
        {isOwner && detail.total_calls > 0 && (
          <div className="ml-auto flex flex-wrap items-center gap-2">
            <DownloadResults
              campaignId={c.id}
              campaignName={c.name}
              filter={filter === "all" ? undefined : filter}
              batch={batch === "all" ? undefined : batch}
              search={query || undefined}
              columns={csvColumns(connect)}
            />
          </div>
        )}
      </div>

      {detail.calls.length === 0 ? (
        <p className="mt-4 font-body text-sm text-gray-500">{query ? `No one here matches "${query}".` : scheduled ? "Calls have not started yet." : "No one to show here yet."}</p>
      ) : (
        <ul className="mt-3 divide-y divide-gray-100 rounded-xl border border-gray-100">
          {detail.calls.map((call) => {
            const b = callBadge(call, connect);
            const live = call.result ? liveLabel(call) : null;
            const sub = [call.name ? call.phone : null, pressedLine(call)].filter(Boolean).join(" · ");
            const values = valuesLine(call);
            return (
              <li key={call.id} className="flex items-center justify-between gap-3 px-4 py-2.5">
                <div className="min-w-0">
                  <p className="truncate font-body text-sm font-medium text-on-surface">{call.name || call.phone}</p>
                  {sub && <p className="font-body text-xs text-gray-500">{sub}</p>}
                  {values && <p className="truncate font-body text-xs text-gray-400">{values}</p>}
                  <AiCallDetails call={call} campaignId={c.id} />
                </div>
                <div className="flex shrink-0 flex-wrap items-center justify-end gap-1.5">
                  {batches.length >= 2 && call.batch_id && batchById.has(call.batch_id) && (
                    <span className="hidden font-body text-xs text-gray-400 sm:inline">{batchShort(batchById.get(call.batch_id)!)}</span>
                  )}
                  {live && <Pill label={live} cls={LIVE_CLS} />}
                  <Pill label={b.label} cls={b.cls} />
                  {canManage && <RemoveFromQueue campaignId={c.id} call={call} onDone={load} />}
                </div>
              </li>
            );
          })}
        </ul>
      )}
      {detail.total_calls > PAGE && detail.calls.length > 0 && (
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <button type="button" onClick={() => setOffset((o) => Math.max(0, o - PAGE))} disabled={!page.hasPrev} className={secondaryBtn}>Previous</button>
          <button type="button" onClick={() => setOffset((o) => o + PAGE)} disabled={!page.hasNext} className={secondaryBtn}>Next</button>
          <span className="font-body text-sm text-gray-500">{page.text}</span>
        </div>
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
                  {formatDate(new Date(r.created_at))}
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
