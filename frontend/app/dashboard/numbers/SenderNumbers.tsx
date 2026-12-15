"use client";

import { useMemo, useState, type ReactNode } from "react";
import Link from "next/link";
import {
  Check, ChevronDown, ChevronUp, Copy, ExternalLink, Hourglass, Lock, PauseCircle, Phone,
  PlayCircle, RefreshCw, Search, ShieldAlert, Star, Sunrise, Trash2, X,
} from "lucide-react";
import { AiraLoader } from "@/components/AiraLoader";
import { cn, formatPhone } from "@/lib/utils";
import { pickState, type NumberJobs, type PickJob } from "./NumberJobsPanel";
import {
  QUALITY_COLOR, QUALITY_LABEL, UNLIMITED_TIER, WHATSAPP_MANAGER_URL, formatLimit, formatMetaStatus,
  type PhoneNumber,
} from "./types";

type Filter = "all" | "primary" | "standby" | "meta" | "paused";
type Tone = "ok" | "warn" | "info" | "bad" | "muted";

const TONE_TEXT: Record<Tone, string> = {
  ok: "text-emerald-700",
  warn: "text-amber-800",
  info: "text-sky-700",
  bad: "text-rose-700",
  muted: "text-on-surface-muted",
};
const TONE_DOT: Record<Tone, string> = {
  ok: "bg-emerald-500",
  warn: "bg-amber-500",
  info: "bg-sky-500",
  bad: "bg-rose-500",
  muted: "bg-on-surface-muted/40",
};

const needsMetaCheck = (n: PhoneNumber) => n.health?.state === "meta_pending";

/** What Meta says about an unverified number, in words. */
function metaReason(n: PhoneNumber): string {
  const h = n.health;
  if (!h) return "Not verified";
  if (h.meta_code_verification === "NOT_VERIFIED" || h.meta_status === "PENDING" || h.meta_status === "UNVERIFIED") {
    return "Phone number not verified";
  }
  return h.meta_status === null ? "Not synced from Meta yet" : formatMetaStatus(h.meta_status);
}

/** One status per number, most urgent first. */
function statusOf(n: PhoneNumber): { label: string; tone: Tone } {
  const h = n.health;
  if (h?.state === "meta_pending") return { label: "Can't send", tone: "bad" };
  if (n.paused_outbound) return { label: "Paused", tone: "warn" };
  if (n.locked) return { label: "Over plan limit", tone: "warn" };
  if (h?.state === "resting") return { label: `Resting · day ${Math.min(h.rest_day, h.rest_days)} of ${h.rest_days}`, tone: "warn" };
  if (h?.state === "warming") return { label: `Warming up · day ${h.warm_up_day} of ${h.warm_up_days}`, tone: "info" };
  return { label: "Active", tone: "ok" };
}

function qualityOf(n: PhoneNumber): { label: string; dot: string } {
  return n.quality_rating
    ? { label: QUALITY_LABEL[n.quality_rating], dot: QUALITY_COLOR[n.quality_rating] }
    : { label: "Not rated", dot: "bg-on-surface-muted/40" };
}

const OWN_JOBS: [PickJob, string][] = [["otp", "OTP codes"], ["alerts", "alerts"]];

/** The jobs this number does today, the way the senders pick numbers. */
function jobsOf(n: PhoneNumber, jobs: NumberJobs | null, numbers: PhoneNumber[]): string {
  if (!jobs || needsMetaCheck(n)) return "None until Meta verifies it";
  const out: string[] = [];
  const reach = pickState("reach", jobs, numbers);
  if (reach.inUse ? reach.picked?.id === n.id : jobs.reach_ids.includes(n.id)) {
    out.push(reach.inUse || n.id === jobs.main_id ? "Broadcasts" : "Broadcast backup");
  }
  for (const [job, label] of OWN_JOBS) {
    const st = pickState(job, jobs, numbers);
    const sender = st.inUse ? st.picked?.id : jobs.default_sender_id ?? jobs.main_id;
    if (sender === n.id) out.push(label);
  }
  out.push("replies to its own chats");
  const text = out.join(", ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** Sent in the last 24 h: against the number's own warm-up cap, or its part of the shared limit. */
function sentOf(n: PhoneNumber, sharedLimit: number) {
  const sent = n.health?.sent_24h ?? 0;
  const cap = n.health?.broadcast_cap ?? null;
  const noBroadcasts = n.health?.state === "resting" || n.health?.state === "meta_pending";
  if (noBroadcasts) return { sent, of: null, pct: 0, note: n.health?.state === "resting" ? "No broadcasts while resting" : "Can't send yet" };
  if (n.health?.state === "warming" && cap !== null && cap > 0) {
    return { sent, of: cap, pct: Math.min((sent / cap) * 100, 100), note: "Warm-up limit" };
  }
  const shared = sharedLimit > 0 && sharedLimit < UNLIMITED_TIER;
  return { sent, of: shared ? sharedLimit : null, pct: shared ? Math.min((sent / sharedLimit) * 100, 100) : 0, note: null };
}

const pctText = (pct: number, sent: number) => (pct < 1 && sent > 0 ? "<1%" : `${Math.round(pct)}%`);

export type NumberActions = {
  canManage: boolean;
  /** Active numbers: the last active one can't be removed. */
  activeCount: number;
  syncingId: string | null;
  pausingId: string | null;
  copiedId: string | null;
  onSync: (id: string) => void;
  onTogglePause: (n: PhoneNumber) => void;
  onSetPrimary: (id: string) => void;
  onDelete: (id: string) => void;
  onCopy: (id: string, number: string) => void;
};

function MetaChip({ n }: { n: PhoneNumber }) {
  return needsMetaCheck(n) ? (
    <span title={metaReason(n)} className="inline-flex items-center gap-1 whitespace-nowrap rounded-full bg-rose-50 px-2.5 py-1 font-label text-xs font-bold text-rose-700">
      <ShieldAlert size={12} aria-hidden="true" /> Needs Meta check
    </span>
  ) : (
    <span className="inline-flex items-center gap-1 whitespace-nowrap rounded-full bg-primary-50 px-2.5 py-1 font-label text-xs font-bold text-[var(--primary-800)]">
      <Check size={12} aria-hidden="true" /> Verified
    </span>
  );
}

function SentBar({ n, sharedLimit, compact = false }: { n: PhoneNumber; sharedLimit: number; compact?: boolean }) {
  const s = sentOf(n, sharedLimit);
  if (s.note && s.of === null) {
    return <span className="font-body text-xs text-on-surface-muted">{s.note}</span>;
  }
  const bar = s.pct > 80 ? "bg-red-500" : s.pct > 50 ? "bg-amber-500" : "bg-primary";
  return (
    <div className={cn("flex min-w-0 items-center gap-2.5", !compact && "flex-col items-stretch gap-1.5")}>
      {!compact && (
        <div className="flex items-baseline justify-between gap-2 font-mono text-xs">
          <span className="font-bold text-on-surface">
            {s.sent.toLocaleString()}
            {s.of !== null && <span className="font-medium text-on-surface-muted"> / {formatLimit(s.of)}</span>}
          </span>
          {s.of !== null && <span className="text-on-surface-muted">{pctText(s.pct, s.sent)}</span>}
        </div>
      )}
      {s.of !== null && (
        <div className={cn("h-1.5 min-w-0 overflow-hidden rounded-full bg-surface-mid", compact && "flex-1")} title={s.note ?? "Of the daily limit all your numbers share"}>
          <div className={cn("h-full rounded-full", bar)} style={{ width: `${Math.max(s.pct, s.sent > 0 ? 2 : 0)}%` }} />
        </div>
      )}
      {compact && (
        <span className="shrink-0 font-mono text-[11px] text-on-surface-muted">
          {s.sent.toLocaleString()} sent{s.of !== null && ` · ${pctText(s.pct, s.sent)}`}
        </span>
      )}
    </div>
  );
}

const btn2 = "inline-flex h-9 items-center gap-1.5 whitespace-nowrap rounded-xl border border-border bg-white px-3 font-label text-xs font-bold text-on-surface transition-colors hover:bg-surface-low disabled:cursor-not-allowed disabled:opacity-50";

/** Opened row: what it does, its IDs, the right notice for its state, and its actions. */
function Details({ n, jobs, numbers, a, qualitySteps }: {
  n: PhoneNumber; jobs: NumberJobs | null; numbers: PhoneNumber[]; a: NumberActions;
  qualitySteps: (n: PhoneNumber) => ReactNode;
}) {
  const h = n.health;
  const showsQualitySteps = n.quality_rating !== null && n.quality_rating !== "green";
  const lastActive = a.activeCount === 1 && n.status === "active";
  return (
    <div className="space-y-3 rounded-2xl bg-surface-low p-4">
      <dl className="grid gap-x-6 gap-y-3 font-body text-xs sm:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)_minmax(0,1fr)]">
        <div>
          <dt className="text-on-surface-muted">Does these jobs</dt>
          <dd className="mt-0.5 font-semibold text-on-surface">{jobsOf(n, jobs, numbers)}</dd>
        </div>
        <div>
          <dt className="text-on-surface-muted">Phone number</dt>
          <dd className="mt-0.5 flex items-center gap-1 font-mono font-bold text-on-surface">
            {formatPhone(n.number)}
            <button onClick={() => a.onCopy(n.id, n.number)} aria-label="Copy number" title="Copy phone number"
              className="inline-flex h-7 w-7 items-center justify-center rounded-lg text-on-surface-muted hover:bg-white hover:text-on-surface">
              {a.copiedId === n.id ? <Check size={12} className="text-emerald-600" /> : <Copy size={12} />}
            </button>
          </dd>
        </div>
        <div>
          <dt className="text-on-surface-muted">Meta number ID</dt>
          <dd className="mt-0.5 truncate font-mono text-on-surface">{n.meta_phone_number_id ?? "Not synced yet"}</dd>
        </div>
      </dl>

      {h?.state === "resting" && (
        <p className="flex items-start gap-2 rounded-xl bg-amber-50 px-3 py-2.5 font-body text-xs text-amber-900">
          <Hourglass size={13} className="mt-0.5 shrink-0 text-amber-700" aria-hidden="true" />
          Resting after a Red rating: still replying to chats, but no broadcasts. After {h.rest_days} days, once Meta shows it
          Green, it becomes a backup number again.
        </p>
      )}
      {h?.state === "warming" && !showsQualitySteps && (
        <p className="flex items-start gap-2 rounded-xl bg-sky-50 px-3 py-2.5 font-body text-xs text-sky-900">
          <Sunrise size={13} className="mt-0.5 shrink-0 text-sky-700" aria-hidden="true" />
          {h.broadcast_cap !== null
            ? `Warming up: broadcasts from this number are limited to ${h.broadcast_cap.toLocaleString()} today and reach the full limit on day ${h.warm_up_days}. Replies aren't limited.`
            : `Warming up: broadcasts reach the full limit on day ${h.warm_up_days}. Replies aren't limited.`}
        </p>
      )}
      {n.locked && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl bg-amber-50 px-3 py-2.5 font-body text-xs text-amber-900">
          <span className="flex items-start gap-2">
            <Lock size={13} className="mt-0.5 shrink-0 text-amber-700" aria-hidden="true" />
            This number is over your plan&apos;s number limit. Make it the main number to use it, or upgrade for more slots.
          </span>
          <Link href="/dashboard/subscriptions" className="font-label text-xs font-bold text-primary hover:underline">Upgrade</Link>
        </div>
      )}
      {showsQualitySteps && qualitySteps(n)}

      {a.canManage && (
        <div className="flex flex-wrap items-center gap-2">
          {n.role !== "primary" && n.role !== "archived" && (
            <button onClick={() => a.onSetPrimary(n.id)} className={cn(btn2, "border-primary-200 text-[var(--primary-800)]")}>
              <Star size={12} aria-hidden="true" /> Make main
            </button>
          )}
          <button
            onClick={() => a.onTogglePause(n)}
            disabled={a.pausingId === n.id || (n.locked && n.paused_outbound)}
            title={n.locked && n.paused_outbound ? "Locked by your plan's number limit: upgrade to resume" : undefined}
            className={btn2}
          >
            {n.paused_outbound ? <PlayCircle size={13} aria-hidden="true" /> : <PauseCircle size={13} aria-hidden="true" />}
            {n.paused_outbound ? "Resume sending" : "Pause sending"}
          </button>
          <button
            onClick={() => a.onDelete(n.id)}
            disabled={lastActive}
            title={lastActive ? "You can't remove your only active number" : undefined}
            className="inline-flex h-9 items-center gap-1.5 rounded-xl px-2 font-label text-xs font-bold text-red-700 hover:bg-red-50 disabled:cursor-not-allowed disabled:opacity-40"
          >
            <Trash2 size={13} aria-hidden="true" /> Remove
          </button>
        </div>
      )}
    </div>
  );
}

/** Opened row for a number Meta hasn't verified: why, how to fix it, and check again. */
function MetaHelp({ n, a }: { n: PhoneNumber; a: NumberActions }) {
  const lastActive = a.activeCount === 1 && n.status === "active";
  return (
    <div className="flex flex-wrap items-start justify-between gap-x-8 gap-y-4 rounded-2xl border border-rose-200 bg-white p-4">
      <div className="min-w-0 max-w-xl space-y-2 font-body text-xs text-on-surface">
        <p className="font-display text-sm font-bold text-rose-800">Meta hasn&apos;t verified this number yet</p>
        <p>
          It can&apos;t send messages or take any jobs until Meta does. Meta says: <strong>{metaReason(n)}</strong>.
        </p>
        <ol className="list-decimal space-y-1 pl-4 text-on-surface-muted">
          <li>In WhatsApp Manager, verify the number with the code Meta sends to it, and wait for the display name to be approved.</li>
          <li>Come back here and press Check again.</li>
        </ol>
      </div>
      <div className="flex flex-wrap items-center gap-3">
        {a.canManage && (
          <button
            onClick={() => a.onSync(n.id)}
            disabled={a.syncingId === n.id}
            className="inline-flex h-9 items-center gap-2 rounded-xl bg-primary px-3.5 font-label text-xs font-bold text-white shadow-sm transition-colors hover:bg-primary-dark disabled:opacity-50"
          >
            <RefreshCw size={13} className={a.syncingId === n.id ? "animate-spin" : ""} aria-hidden="true" />
            Check again with Meta
          </button>
        )}
        <a href={WHATSAPP_MANAGER_URL} target="_blank" rel="noopener noreferrer"
          className="inline-flex items-center gap-1 font-label text-xs font-bold text-primary underline-offset-2 hover:underline">
          How to verify <ExternalLink size={11} aria-hidden="true" />
        </a>
        {a.canManage && (
          <button onClick={() => a.onDelete(n.id)} disabled={lastActive}
            className="font-label text-xs font-bold text-red-700 hover:underline disabled:opacity-40">
            Remove
          </button>
        )}
      </div>
    </div>
  );
}

// The table needs ~850px, so it starts at xl; below that each number is a card row.
const GRID = "xl:grid xl:grid-cols-[minmax(180px,2fr)_140px_90px_minmax(120px,1fr)_minmax(140px,1.3fr)_72px] xl:items-center xl:gap-3";

/** "Sender numbers": filters, the Meta-check notice, and one row per number that opens to its details. */
export function SenderNumbers({
  numbers, jobs, loading, sharedLimit, broadcastsPaused, actions: a, syncingAll, onSyncAll, qualitySteps,
}: {
  numbers: PhoneNumber[];
  jobs: NumberJobs | null;
  loading: boolean;
  /** Meta's one daily limit for the business (0 = not known). */
  sharedLimit: number;
  broadcastsPaused: boolean;
  actions: NumberActions;
  syncingAll: boolean;
  onSyncAll: () => void;
  qualitySteps: (n: PhoneNumber) => ReactNode;
}) {
  const [filter, setFilter] = useState<Filter>("all");
  const [query, setQuery] = useState("");
  const [openId, setOpenId] = useState<string | null>(null);

  const counts = useMemo(() => ({
    all: numbers.length,
    primary: numbers.filter((n) => n.role === "primary").length,
    standby: numbers.filter((n) => n.role === "standby").length,
    meta: numbers.filter(needsMetaCheck).length,
    paused: numbers.filter((n) => n.paused_outbound).length,
  }), [numbers]);

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return numbers.filter((n) => {
      if (q && !n.display_name.toLowerCase().includes(q) && !n.number.toLowerCase().includes(q)) return false;
      if (filter === "primary") return n.role === "primary";
      if (filter === "standby") return n.role === "standby";
      if (filter === "meta") return needsMetaCheck(n);
      if (filter === "paused") return n.paused_outbound;
      return true;
    });
  }, [numbers, query, filter]);

  const filters: { key: Filter; label: string; phone: boolean }[] = [
    { key: "all", label: "All", phone: true },
    { key: "primary", label: "Main", phone: false },
    { key: "standby", label: "Backup", phone: false },
    { key: "meta", label: "Needs Meta check", phone: counts.meta > 0 },
    { key: "paused", label: "Paused", phone: counts.paused > 0 },
  ];
  const firstUnverified = numbers.find(needsMetaCheck);

  return (
    <section aria-label="Sender numbers" className="min-w-0 rounded-2xl bg-surface shadow-card ring-1 ring-[#c4c7c7]/15 md:rounded-card">
      <div className="space-y-4 p-4 md:p-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 className="font-display text-base font-bold text-on-surface md:text-lg">Sender numbers</h2>
          {numbers.length > 0 && (
            <div className="flex flex-wrap items-center gap-2">
              <div role="group" aria-label="Show" className="flex items-center gap-0.5 rounded-xl bg-surface-low p-1">
                {filters.map((f) => (
                  <button
                    key={f.key}
                    onClick={() => setFilter(f.key)}
                    aria-pressed={filter === f.key}
                    className={cn(
                      "h-8 whitespace-nowrap rounded-lg px-2.5 font-label text-xs font-bold transition-colors",
                      f.phone ? "inline-flex items-center" : "hidden md:inline-flex md:items-center",
                      filter === f.key ? "bg-white text-on-surface shadow-2xs" : "text-on-surface-muted hover:text-on-surface"
                    )}
                  >
                    {f.label}
                    <span className={cn("ml-1 tabular-nums", f.key === "meta" && counts.meta > 0 ? "text-rose-600" : "text-on-surface-muted")}>
                      {counts[f.key]}
                    </span>
                  </button>
                ))}
              </div>
              <div className="relative hidden md:block">
                <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-on-surface-muted" aria-hidden="true" />
                <input
                  type="text"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="Search name or number"
                  aria-label="Search numbers"
                  className="h-10 w-56 rounded-xl border border-border/80 bg-white pl-9 pr-8 font-body text-[13px] text-on-surface placeholder:text-on-surface-muted/70 focus:border-primary/40 focus:outline-none focus:ring-2 focus:ring-primary/20"
                />
                {query && (
                  <button onClick={() => setQuery("")} aria-label="Clear search"
                    className="absolute right-2.5 top-1/2 -translate-y-1/2 text-on-surface-muted hover:text-on-surface">
                    <X size={13} />
                  </button>
                )}
              </div>
            </div>
          )}
        </div>

        {firstUnverified && (
          <div className="flex items-center gap-3 rounded-xl border border-rose-200 bg-rose-50 px-4 py-2.5 font-body text-[13px] text-rose-900">
            <ShieldAlert size={15} className="shrink-0 text-rose-700" aria-hidden="true" />
            <span className="min-w-0 flex-1">
              {counts.meta === 1 ? "1 number can't send until Meta verifies it." : `${counts.meta} numbers can't send until Meta verifies them.`}
            </span>
            <button
              onClick={() => { setFilter("meta"); setOpenId(firstUnverified.id); }}
              className="shrink-0 rounded-lg border border-rose-200 bg-white px-3 py-1.5 font-label text-xs font-bold text-rose-800 hover:bg-rose-100"
            >
              Review
            </button>
          </div>
        )}
        {broadcastsPaused && (
          <div className="flex items-start gap-3 rounded-xl border border-amber-200 bg-amber-50 px-4 py-2.5 font-body text-[13px] text-amber-900">
            <PauseCircle size={15} className="mt-0.5 shrink-0 text-amber-700" aria-hidden="true" />
            <span>
              <strong>Broadcasts paused.</strong> Your main number is Red and resting. It still replies to chats. Add a backup
              number so broadcasts can continue from it.
            </span>
          </div>
        )}
      </div>

      {loading ? (
        <AiraLoader inline className="min-h-[200px]" />
      ) : numbers.length === 0 ? (
        <div className="mx-auto max-w-md space-y-4 px-4 pb-12 pt-4 text-center">
          <div className="mx-auto flex h-14 w-14 items-center justify-center rounded-2xl border border-primary-100 bg-primary-50 text-primary">
            <Phone size={26} aria-hidden="true" />
          </div>
          <div>
            <h3 className="font-display text-lg font-bold text-on-surface">No sender numbers yet</h3>
            <p className="mt-1 font-body text-xs leading-relaxed text-on-surface-muted">
              Connect your WhatsApp Business Account in Settings, then press Sync from Meta to bring in your numbers.
            </p>
          </div>
          <div className="flex flex-wrap justify-center gap-2">
            <Link href="/dashboard/settings/connect-channels" className={btn2}>Connect WhatsApp</Link>
            {a.canManage && (
              <button onClick={onSyncAll} disabled={syncingAll}
                className="inline-flex h-9 items-center gap-2 rounded-xl bg-primary px-4 font-label text-xs font-bold text-white shadow-sm hover:bg-primary-dark disabled:opacity-50">
                <RefreshCw size={13} className={syncingAll ? "animate-spin" : ""} aria-hidden="true" />
                {syncingAll ? "Syncing…" : "Sync from Meta"}
              </button>
            )}
          </div>
        </div>
      ) : shown.length === 0 ? (
        <div className="px-4 pb-10 pt-2 text-center">
          <p className="font-body text-sm text-on-surface-muted">
            {filter === "meta" ? "Every number is verified by Meta." : "No numbers match this search or filter."}
          </p>
          <button onClick={() => { setQuery(""); setFilter("all"); }} className="mt-2 font-label text-xs font-bold text-primary hover:underline">
            Show all numbers
          </button>
        </div>
      ) : (
        <div className="border-t border-border/70">
          <div className={cn(GRID, "hidden bg-surface-low/60 px-6 py-2.5 font-label text-[11px] font-bold uppercase tracking-wide text-on-surface-muted")}>
            <span>Number</span><span>Meta check</span><span>Quality</span><span>Status</span><span>Sent in 24 h</span>
            <span className="sr-only">Actions</span>
          </div>
          <ul>
            {shown.map((n) => {
              const open = openId === n.id;
              const unverified = needsMetaCheck(n);
              const status = statusOf(n);
              const quality = qualityOf(n);
              const main = n.role === "primary";
              const toggle = () => setOpenId(open ? null : n.id);
              return (
                <li key={n.id} className={cn("border-b border-border/60 last:border-b-0", unverified && "bg-rose-50/30")}>
                  <div className={cn(GRID, "flex items-start gap-3 px-4 py-3.5 md:px-6")}>
                    {/* Number: name, role, phone (+ on a phone: one status line and the sent bar) */}
                    <div className="flex min-w-0 flex-1 items-start gap-3">
                      <span className={cn(
                        "flex h-10 w-10 shrink-0 items-center justify-center rounded-xl",
                        main ? "bg-primary text-white" : unverified ? "bg-surface-mid text-on-surface-muted" : "bg-primary-50 text-primary"
                      )}>
                        <Phone size={17} aria-hidden="true" />
                      </span>
                      <div className="min-w-0 flex-1 space-y-1">
                        <div className="flex min-w-0 items-center gap-2">
                          <span className="truncate font-display text-sm font-bold text-on-surface" title={n.display_name}>{n.display_name}</span>
                          <span className={cn(
                            "shrink-0 rounded-md px-1.5 py-px font-label text-[10px] font-bold uppercase tracking-wide",
                            main ? "bg-primary-50 text-[var(--primary-800)]" : "bg-amber-50 text-amber-800"
                          )}>
                            {main ? "Main" : "Backup"}
                          </span>
                        </div>
                        <span className="hidden font-mono text-xs text-on-surface-muted xl:block">{formatPhone(n.number)}</span>
                        <span className={cn("flex items-center gap-1.5 font-body text-xs font-semibold xl:hidden", TONE_TEXT[unverified ? "bad" : "muted"])}>
                          <span className={cn("h-1.5 w-1.5 shrink-0 rounded-full", TONE_DOT[unverified ? "bad" : status.tone])} />
                          {unverified ? "Needs Meta check · Can't send" : `Verified · ${quality.label} quality · ${status.label}`}
                        </span>
                        {!unverified && <div className="pt-1 xl:hidden"><SentBar n={n} sharedLimit={sharedLimit} compact /></div>}
                      </div>
                    </div>
                    <span className="hidden xl:block"><MetaChip n={n} /></span>
                    <span className="hidden items-center gap-1.5 font-body text-[13px] font-semibold text-on-surface xl:flex">
                      <span className={cn("h-2 w-2 rounded-full", quality.dot)} />{quality.label}
                    </span>
                    <span className={cn("hidden font-body text-[13px] font-semibold xl:block", TONE_TEXT[status.tone])}>{status.label}</span>
                    <div className="hidden xl:block"><SentBar n={n} sharedLimit={sharedLimit} /></div>
                    <div className="flex shrink-0 items-center justify-end gap-1">
                      {a.canManage && !unverified && (
                        <button onClick={() => a.onSync(n.id)} disabled={a.syncingId === n.id}
                          aria-label={`Sync ${n.display_name} from Meta`} title="Pull the latest status, quality and limit from Meta"
                          className="hidden h-8 w-8 items-center justify-center rounded-lg text-on-surface-muted hover:bg-surface-low hover:text-on-surface disabled:opacity-50 xl:inline-flex">
                          <RefreshCw size={14} className={a.syncingId === n.id ? "animate-spin text-primary" : ""} />
                        </button>
                      )}
                      <button onClick={toggle} aria-expanded={open} aria-label={`Details for ${n.display_name}`}
                        className={cn("inline-flex h-8 w-8 items-center justify-center rounded-lg transition-colors",
                          open ? "bg-primary-50 text-primary" : "bg-surface-low text-on-surface hover:bg-surface-mid")}>
                        {open ? <ChevronUp size={15} /> : <ChevronDown size={15} />}
                      </button>
                    </div>
                  </div>
                  {open && (
                    <div className="px-4 pb-4 md:px-6">
                      {unverified ? <MetaHelp n={n} a={a} /> : <Details n={n} jobs={jobs} numbers={numbers} a={a} qualitySteps={qualitySteps} />}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </section>
  );
}
