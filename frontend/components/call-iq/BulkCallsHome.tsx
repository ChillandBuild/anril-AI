"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { Copy, Eye, EyeOff, Loader2, MoreHorizontal, PhoneCall, Plus, RotateCcw, Search, Square } from "lucide-react";
import { cn } from "@/lib/utils";
import { indiaTimeText, rupeesText, usageOf, voiceCampaigns, type CampaignSummary, type VoiceConfig, type VoiceRecording } from "@/lib/voiceCampaigns";
import { campaignBadge } from "./BulkCallsResults";
import { BulkCallsRecordings } from "./BulkCallsRecordings";
import { BulkCallsCallAi } from "./BulkCallsCallAi";
import { useInterestedCount } from "./InterestedLeads";
import { useCampaignAction } from "./useCampaignAction";
import { useCampaignDelete } from "./useCampaignDelete";
import { BulkCallsCallAgain } from "./BulkCallsCallAgain";
import { useCanManageBulkCalls, useDebounced } from "./bulkCallsHooks";
import { canDelete, type CampaignAction } from "@/lib/bulkCallsActions";

const POLL_MS = 5000;

function errText(err: unknown): string {
  return err instanceof Error ? err.message : "Something went wrong. Please try again.";
}

const rupees = rupeesText;

function startsAt(iso: string | null | undefined): string | null {
  return indiaTimeText(iso) || null;
}

/** The shared badge, with a "Scheduled" case that the results file does not know. */
function badgeFor(c: CampaignSummary): { label: string; cls: string; note: string | null } {
  if (c.status !== "scheduled") return campaignBadge(c);
  const at = startsAt(c.scheduled_for);
  return { label: at ? `Scheduled · ${at}` : "Scheduled", cls: "bg-gray-50 text-gray-600 border-gray-200", note: null };
}

const CARD = "rounded-2xl border border-gray-100 bg-white p-4 shadow-sm md:p-5";
const SMALL_BTN = "rounded-lg border border-gray-200 px-3 py-1.5 font-label text-xs font-semibold text-on-surface hover:bg-gray-50 disabled:opacity-50";
const PRIMARY_BTN = "inline-flex items-center gap-2 rounded-xl bg-primary px-5 py-2.5 font-label text-sm font-semibold text-white hover:bg-primary/90";

function Tile({ label, children, hint }: { label: string; children: React.ReactNode; hint?: React.ReactNode }) {
  return (
    <div className="rounded-2xl border border-gray-100 bg-white px-4 py-3 shadow-sm">
      <p className="font-body text-xs text-on-surface-muted">{label}</p>
      <p className="mt-0.5 font-headline text-xl font-bold text-on-surface">{children}</p>
      {hint}
    </div>
  );
}

function Tiles({ config }: { config: VoiceConfig }) {
  const usage = usageOf(config);
  const last4 = (config.caller_id ?? "").replace(/\D/g, "").slice(-4);
  const pct = usage.monthly_cap > 0 ? Math.min(100, Math.round((usage.answered_this_month / usage.monthly_cap) * 100)) : 0;
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
      <Tile label="Your calling number" hint={<p className="font-body text-xs text-on-surface-muted">People see this number</p>}>
        {last4 ? `+91 …${last4}` : "Not set up yet"}
      </Tile>
      <Tile
        label="Answered calls this month"
        hint={usage.monthly_cap > 0 && (
          <div
            role="progressbar"
            aria-label="Answered calls this month"
            aria-valuemin={0}
            aria-valuemax={usage.monthly_cap}
            aria-valuenow={Math.min(usage.answered_this_month, usage.monthly_cap)}
            className="mt-2 h-1.5 overflow-hidden rounded-full bg-gray-100"
          >
            <div className="h-full rounded-full bg-primary" style={{ width: `${pct}%` }} />
          </div>
        )}
      >
        {usage.answered_this_month.toLocaleString("en-IN")}
        {usage.monthly_cap > 0 && <span className="ml-1 font-body text-xs font-normal text-on-surface-muted">of {usage.monthly_cap.toLocaleString("en-IN")}</span>}
      </Tile>
      <Tile label="Spent this month">{rupees(usage.rupees_this_month)}</Tile>
      <Tile label="Calling hours" hint={<p className="font-body text-xs text-on-surface-muted">{config.at_a_time} {config.at_a_time === 1 ? "call" : "calls"} at a time</p>}>
        {config.calling_hours}
      </Tile>
    </div>
  );
}

function HowItWorks() {
  const steps = [
    ["1. Upload a recording", 'Your own voice message. It must end with "press 1 if interested".'],
    ["2. Pick who to call", "A saved group from Customers, or a file of numbers."],
    ["3. Press Start", "Anril calls everyone. Whoever presses 1 talks to your telecaller, or goes to the call-back list."],
  ];
  return (
    <div className={CARD}>
      <h3 className="font-headline text-base font-bold text-on-surface">How Bulk Calls works</h3>
      <div className="mt-3 grid gap-3 sm:grid-cols-3">
        {steps.map(([title, text]) => (
          <div key={title} className="rounded-xl border border-primary-100 bg-primary-50 px-3 py-2.5">
            <p className="font-label text-sm font-bold text-primary-700">{title}</p>
            <p className="mt-0.5 font-body text-sm text-on-surface">{text}</p>
          </div>
        ))}
      </div>
    </div>
  );
}

/** The row's ⋯ button: "Copy settings into a new campaign", and for a finished or stopped one "Hide from this
 * list" (or "Put back on the list"). Closes on a click outside or Escape. */
function MoreMenu({ name, onCopy, onHide, hidden }: { name: string; onCopy: () => void; onHide?: () => void; hidden: boolean }) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const outside = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    const escape = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", outside);
    document.addEventListener("keydown", escape);
    return () => { document.removeEventListener("mousedown", outside); document.removeEventListener("keydown", escape); };
  }, [open]);
  return (
    <div ref={box} className="relative">
      <button type="button" onClick={() => setOpen((o) => !o)} aria-label={`More for ${name}`} aria-haspopup="menu" aria-expanded={open} className={cn(SMALL_BTN, "px-2")}>
        <MoreHorizontal size={14} />
      </button>
      {open && (
        <div role="menu" className="absolute right-0 z-20 mt-1 w-64 rounded-xl border border-gray-100 bg-white py-1 shadow-lg">
          <button type="button" role="menuitem" onClick={() => { setOpen(false); onCopy(); }} className="flex w-full items-center gap-2 px-4 py-2.5 text-left font-label text-sm text-on-surface hover:bg-surface-low">
            <Copy size={14} /> Copy settings into a new campaign
          </button>
          {onHide && (
            <button type="button" role="menuitem" onClick={() => { setOpen(false); onHide(); }} className="flex w-full items-center gap-2 px-4 py-2.5 text-left font-label text-sm text-on-surface hover:bg-surface-low">
              {hidden ? <Eye size={14} /> : <EyeOff size={14} />} {hidden ? "Put back on the list" : "Hide from this list"}
            </button>
          )}
        </div>
      )}
    </div>
  );
}

function CampaignRow({ c, ticked, onTick, canManage, busy, hidden, callingHours, againOpen, onAgain, onOpen, onAction, onAdd, onCopy, onHide, onCalledAgain }: {
  c: CampaignSummary;
  ticked: boolean;
  onTick: () => void;
  /** False for view-only staff: only "View results" is left. */
  canManage: boolean;
  busy: boolean;
  onOpen: () => void;
  onAction: (action: CampaignAction) => void;
  hidden: boolean;
  callingHours: string;
  againOpen: boolean;
  onAgain: (open: boolean) => void;
  onHide: () => void;
  onCalledAgain: () => void;
  onAdd: () => void;
  onCopy: () => void;
}) {
  const ended = c.status === "done" || c.status === "stopped";
  const b = badgeFor(c);
  const called = c.counts.interested + c.counts.not_interested + c.counts.no_answer;
  const pct = c.total_count > 0 ? Math.min(100, Math.round((called / c.total_count) * 100)) : 0;
  const talked = c.on_interested === "connect" ? Math.min(c.counts.talked_live ?? 0, c.counts.interested) : null;
  const parts = [
    c.status === "scheduled" || c.status === "draft" ? `${c.total_count} to call` : `${called} of ${c.total_count} called`,
    c.status === "scheduled" || c.status === "draft" ? null : `${c.counts.interested} interested`,
    talked !== null && c.status !== "scheduled" ? `${talked} talked live` : null,
    c.status === "scheduled" || c.status === "draft" ? null : `${c.counts.no_answer} no answer`,
    rupees(c.cost_inr ?? 0),
  ].filter(Boolean);
  return (
    <li className="flex flex-wrap items-center gap-3 py-3">
      {canManage && (
        <input type="checkbox" checked={ticked} onChange={onTick} disabled={!canDelete(c)} aria-label={`Select ${c.name}`} className="h-4 w-4 shrink-0 accent-primary disabled:opacity-40" />
      )}
      <div className="min-w-0 flex-1 basis-56">
        <div className="flex flex-wrap items-center gap-2">
          <p className="truncate font-body text-sm font-semibold text-on-surface">{c.name}</p>
          <span className={cn("shrink-0 rounded-full border px-2.5 py-0.5 font-label text-[11px] font-bold", b.cls)}>{b.label}</span>
        </div>
        <p className="font-body text-xs text-on-surface-muted">{parts.join(" · ")}</p>
        {b.note && <p className="font-body text-xs text-amber-700">{b.note}</p>}
        {canManage && !canDelete(c) && <p className="font-body text-xs text-on-surface-muted">{c.status === "scheduled" ? "Cancel" : "Stop"} it before deleting</p>}
        {c.status === "running" && (
          <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-gray-100">
            <div className="h-full rounded-full bg-primary transition-all" style={{ width: `${pct}%` }} />
          </div>
        )}
      </div>
      <div className="flex max-w-full shrink-0 flex-wrap items-center gap-2">
        {canManage && ended && c.total_count > 0 && (
          <button type="button" onClick={() => onAgain(!againOpen)} aria-expanded={againOpen} aria-label={`Call ${c.name} again`} className={cn(SMALL_BTN, "inline-flex items-center gap-1")}><RotateCcw size={12} /> Call again</button>
        )}
        {canManage && (c.status === "running" || c.status === "scheduled") && (
          <button type="button" onClick={() => onAction(c.status === "scheduled" ? "cancel" : "stop")} disabled={busy} aria-label={`${c.status === "scheduled" ? "Cancel" : "Stop"} ${c.name}`} className="inline-flex items-center gap-1.5 rounded-lg border border-red-200 px-3 py-1.5 font-label text-xs font-semibold text-red-600 hover:bg-red-50 disabled:opacity-50">
            {busy ? <Loader2 size={12} className="animate-spin" /> : <Square size={11} />} {c.status === "scheduled" ? "Cancel" : "Stop"}
          </button>
        )}
        {canManage && c.status === "draft" && (
          <>
            <button type="button" onClick={() => onAction("start")} disabled={busy} aria-label={`Start ${c.name}`} className={cn(SMALL_BTN, "border-primary-200 text-primary-700")}>Start calling</button>
            <button type="button" onClick={() => onAction("discard")} disabled={busy} aria-label={`Discard ${c.name}`} className={SMALL_BTN}>Discard</button>
          </>
        )}
        {canManage && c.status !== "draft" && (
          <button type="button" onClick={onAdd} aria-label={`Add numbers to ${c.name}`} className={cn(SMALL_BTN, "inline-flex items-center gap-1")}><Plus size={12} /> Add numbers</button>
        )}
        <button type="button" onClick={onOpen} aria-label={`View results of ${c.name}`} className={SMALL_BTN}>View results</button>
        {canManage && c.status !== "draft" && <MoreMenu name={c.name} onCopy={onCopy} onHide={ended ? onHide : undefined} hidden={hidden} />}
      </div>
      {canManage && againOpen && ended && (
        <BulkCallsCallAgain campaignId={c.id} callingHours={callingHours} onClose={() => onAgain(false)} onDone={() => { onAgain(false); onCalledAgain(); }} />
      )}
    </li>
  );
}

function CampaignsCard({ callingHours, onNew, onOpen, onCount, onAdd, onCopy }: {
  callingHours: string;
  onNew: () => void;
  onOpen: (id: string) => void;
  onAdd: (c: CampaignSummary) => void;
  onCopy: (c: CampaignSummary) => void;
  onCount: (count: number) => void;
}) {
  const [rows, setRows] = useState<CampaignSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [againId, setAgainId] = useState<string | null>(null);
  const [showHidden, setShowHidden] = useState(false);
  const [hiddenCount, setHiddenCount] = useState(0);
  const [hideError, setHideError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const query = useDebounced(search.trim());
  const [searchable, setSearchable] = useState(false);   // a box is only worth showing once the list is long
  const canManage = useCanManageBulkCalls();
  const seq = useRef(0);

  const load = useCallback(async () => {
    const my = ++seq.current;
    try {
      const r = await voiceCampaigns.list(showHidden, query);
      if (my !== seq.current) return;
      setRows(r.campaigns);
      setHiddenCount(r.hidden_count ?? 0);
      setError(null);
      if (query) return;   // a search says nothing about how many campaigns there are
      // "No campaigns at all" counts the hidden ones too, so the first-visit guide does not come back.
      if (!showHidden) {
        onCount(r.campaigns.length + (r.hidden_count ?? 0));
        setSearchable(r.campaigns.length + (r.hidden_count ?? 0) > 5);
      } else if (r.campaigns.length === 0) setShowHidden(false);
    } catch (err) {
      if (my === seq.current) setError(errText(err));
    }
  }, [onCount, showHidden, query]);

  useEffect(() => { void load(); }, [load]);

  const live = rows?.some((c) => c.status === "running" || c.status === "scheduled") ?? false;
  useEffect(() => {
    if (!live) return;
    const timer = setInterval(() => { void load(); }, POLL_MS);
    return () => clearInterval(timer);
  }, [live, load]);

  const action = useCampaignAction(load);
  const removal = useCampaignDelete(rows ?? [], async () => { setAgainId(null); await load(); });

  async function hide(id: string) {
    setHideError(null);
    try {
      await voiceCampaigns.hide(id, !showHidden);
      await load();
    } catch (err) {
      setHideError(errText(err));
    }
  }

  return (
    <div className={CARD}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 className="font-headline text-base font-bold text-on-surface">{showHidden ? "Hidden campaigns" : "Campaigns"}</h3>
        {canManage && <button type="button" onClick={onNew} className={PRIMARY_BTN}><PhoneCall size={14} /> New campaign</button>}
      </div>
      {searchable && (
        <label className="mt-3 flex items-center gap-2 rounded-xl border border-gray-200 px-3 py-2">
          <Search size={14} className="shrink-0 text-gray-400" />
          <input type="search" aria-label="Search campaigns by name" placeholder="Search campaigns by name" value={search} maxLength={120} onChange={(e) => { removal.clear(); setSearch(e.target.value); }} className="min-w-0 flex-1 bg-transparent font-body text-sm text-on-surface outline-none" />
        </label>
      )}
      {error && rows && (
        <p role="status" className="mt-3 font-body text-xs text-amber-700">We could not refresh this list just now, so the numbers may be a little old. {live ? "Trying again by itself." : "Refresh the page to try again."}</p>
      )}
      {error && !rows ? (
        <p className="mt-3 font-body text-sm text-red-600">{error}</p>
      ) : !rows ? (
        <p className="mt-3 flex items-center gap-2 font-body text-sm text-gray-500"><Loader2 size={14} className="animate-spin" /> Loading…</p>
      ) : rows.length === 0 && query ? (
        <p className="mt-3 font-body text-sm text-on-surface-muted">No campaign name has &quot;{query}&quot; in it{showHidden ? " among the hidden ones" : ""}.</p>
      ) : rows.length === 0 && hiddenCount === 0 ? (
        <div className="py-6 text-center">
          <p className="font-body text-sm text-on-surface-muted">No campaigns yet.</p>
          {canManage && <button type="button" onClick={onNew} className={cn(PRIMARY_BTN, "mt-3")}>Start your first campaign</button>}
        </div>
      ) : (
        <>
        {canManage && removal.bar}
        <ul className="mt-3 divide-y divide-gray-100 border-t border-gray-100">
          {rows.map((c) => (
            <CampaignRow key={c.id} c={c} ticked={removal.isTicked(c.id)} onTick={() => removal.toggle(c.id)} canManage={canManage} busy={action.busyId === c.id} hidden={showHidden} callingHours={callingHours} againOpen={againId === c.id} onAgain={(open) => setAgainId(open ? c.id : null)} onOpen={() => onOpen(c.id)} onAction={(a) => action.ask(a, c)} onAdd={() => onAdd(c)} onCopy={() => onCopy(c)} onHide={() => void hide(c.id)} onCalledAgain={() => void load()} />
          ))}
        </ul>
        </>
      )}
      {rows?.length === 50 && <p className="mt-3 font-body text-xs text-on-surface-muted">Showing the newest 50. Search by name to find older ones.</p>}
      {(showHidden || hiddenCount > 0) && (
        <button type="button" onClick={() => { removal.clear(); setRows(null); setShowHidden((v) => !v); }} className="mt-3 font-label text-sm font-semibold text-primary hover:underline">
          {showHidden ? "Back to campaigns" : `Show hidden (${hiddenCount})`}
        </button>
      )}
      {(action.error || hideError || removal.error) && <p role="alert" className="mt-3 font-body text-sm text-red-600">{action.error ?? hideError ?? removal.error}</p>}
      {action.modal}
      {removal.modal}
    </div>
  );
}

/** Bulk Calls home: this month's numbers, your campaigns, your saved recordings. */
export function BulkCallsHome({ config, onNewCampaign, onUseRecording, onOpenCampaign, onAddNumbers, onCopy }: {
  config: VoiceConfig;
  onNewCampaign: () => void;
  onUseRecording: (recording: VoiceRecording) => void;
  onOpenCampaign: (id: string) => void;
  onAddNumbers: (c: CampaignSummary) => void;
  onCopy: (c: CampaignSummary) => void;
}) {
  const [campaignCount, setCampaignCount] = useState<number | null>(null);
  const [recordingCount, setRecordingCount] = useState<number | null>(null);
  const firstVisit = campaignCount === 0 && recordingCount === 0;
  const waiting = useInterestedCount(true);

  return (
    <div className="space-y-4">
      {config.paused && (
        <div role="alert" className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-2.5 font-body text-sm font-semibold text-amber-800">
          Calls are paused. Something is wrong on Anril&apos;s side and nobody is being called. Your campaign will carry on by itself once it is fixed.
        </div>
      )}
      <Link
        href="/dashboard/call-iq/bulk-calls/interested"
        className="flex min-h-11 items-center justify-between gap-3 rounded-2xl border border-gray-100 bg-white px-4 py-3 font-label text-sm font-bold text-primary-900 shadow-sm hover:bg-gray-50"
      >
        <span>People who pressed 1{waiting !== null && waiting > 0 ? ` (${waiting} waiting)` : ""}</span>
        <span aria-hidden>&rarr;</span>
      </Link>
      <Tiles config={config} />
      {firstVisit && <HowItWorks />}
      <CampaignsCard callingHours={config.calling_hours} onNew={onNewCampaign} onOpen={onOpenCampaign} onCount={setCampaignCount} onAdd={onAddNumbers} onCopy={onCopy} />
      <BulkCallsCallAi config={config} />
      <BulkCallsRecordings onUse={onUseRecording} onCount={setRecordingCount} />
    </div>
  );
}
