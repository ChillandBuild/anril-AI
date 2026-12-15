"use client";

import { toast } from "sonner";
import { useEffect, useState, useCallback, Suspense, useMemo } from "react";
import Link from "next/link";
import { useSearchParams, useRouter } from "next/navigation";
import {
  X, RefreshCw, Info, ChevronDown, ChevronUp, ChevronRight, ShieldCheck, Activity, ArrowRightLeft, ExternalLink, ShieldAlert, Plus,
} from "lucide-react";
import { API_URL, getAuthHeaders } from "@/lib/api";
import { usePolling } from "@/hooks/usePolling";
import { cn, formatDate } from "@/lib/utils";
import { useAuthRole } from "../contexts/AuthRoleContext";
import { Loader2 } from "lucide-react";

import { NumberJobsPanel, type NumberJobs, type PickJob } from "./NumberJobsPanel";
import { LimitPanel } from "./LimitPanel";
import { SenderNumbers } from "./SenderNumbers";
import {
  META_LEVELS, UNLIMITED_TIER, WHATSAPP_MANAGER_URL, type NumbersPool, type PhoneNumber,
} from "./types";

async function apiFetch<T>(path: string, opts?: RequestInit): Promise<T> {
  const authHeaders = await getAuthHeaders();
  const res = await fetch(`${API_URL}${path}`, {
    headers: { "Content-Type": "application/json", ...authHeaders },
    ...opts,
  });
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    throw new Error(typeof body?.detail === "string" ? body.detail : `API error ${res.status}`);
  }
  return res.json();
}

// ── Tier Guide Banner ─────────────────────────────────────────────────────────

/** "How limits work": Meta's levels and the rules that move a business between them. */
function TierGuide({ onClose }: { onClose: () => void }) {
  return (
    <div className="overflow-hidden rounded-2xl border border-primary-200/70 bg-gradient-to-br from-primary-50/40 via-white to-blue-50/30 shadow-xs">
      <div className="flex items-center justify-between px-5 py-3.5">
        <div className="flex items-center gap-3">
          <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary">
            <Info size={15} />
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-display text-sm font-bold text-on-surface">How WhatsApp messaging limits work</span>
            <span className="rounded-full bg-primary-100/80 px-2 py-0.5 font-label text-[10px] font-bold text-primary">
              Portfolio-level · Since Oct 2025
            </span>
          </div>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="inline-flex h-8 w-8 items-center justify-center rounded-lg text-on-surface-muted transition-colors hover:bg-primary-100 hover:text-on-surface"
          title="Close guide"
          aria-label="Close guide"
        >
          <X size={14} />
        </button>
      </div>

      <div className="px-5 pb-5 pt-1 border-t border-primary-100/80 space-y-4">
        <p className="font-body text-xs text-on-surface-muted leading-relaxed">
          Meta sets <strong>one limit for your whole business portfolio</strong>. Every number shares it, so adding numbers doesn&apos;t add capacity.
          The limit counts <strong>unique people you message outside a 24-hour customer-service window</strong>, in any rolling 24 hours. Replies inside that window don&apos;t count.
        </p>

        {/* Tier progression cards */}
        <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-5 gap-2.5">
          {META_LEVELS.map((t, idx) => (
            <div key={t.label} className="p-3 rounded-xl bg-white border border-border/70 shadow-2xs flex flex-col justify-between">
              <div>
                <div className="flex items-center justify-between gap-1 mb-1.5">
                  <span className={`px-2 py-0.5 rounded-md font-label text-[10px] font-bold border ${t.color}`}>
                    {t.label}
                  </span>
                  <span className="font-mono text-[10px] text-on-surface-muted font-bold">#{idx + 1}</span>
                </div>
                <p className="font-display text-sm font-bold text-on-surface">{t.limit >= UNLIMITED_TIER ? "Unlimited" : `${t.limit.toLocaleString()} / day`}</p>
              </div>
              <p className="font-body text-[11px] text-on-surface-muted mt-2 leading-tight">{t.trigger}</p>
            </div>
          ))}
        </div>

        {/* Key rules */}
        <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5 pt-1">
          {[
            { icon: "✅", title: "Verify your business", text: "Fastest route to 2,000/day. Meta still checks your message quality before approving." },
            { icon: "✅", title: "Message opted-in people", text: "Relevant templates to people who asked to hear from you keep quality high." },
            { icon: "✅", title: "Use half your limit in 7 days", text: "With high-quality messages, Meta raises you one level within 6 hours." },
            { icon: "❌", title: "Avoid cold lists", text: "Blocks and reports lower your quality. Low quality stops upgrades, and if it stays low Meta can cut your limit." },
          ].map((r, i) => (
            <div key={i} className="flex items-start gap-2.5 bg-white/90 rounded-xl p-3 border border-border/60">
              <span className="text-sm shrink-0 mt-0.5">{r.icon}</span>
              <div>
                <p className="font-label text-xs font-bold text-on-surface">{r.title}</p>
                <p className="font-body text-[11px] text-on-surface-muted leading-relaxed mt-0.5">{r.text}</p>
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

// ── Quality: what to do next ─────────────────────────────────────────────────

type MetaHealth = {
  quality_rating: string;
  quality_reasons: string[];
  can_send_message: string | null;
  notes: string[];
  errors: { code: number | null; description: string | null; solution: string | null }[];
};

const SEND_STATE: Record<string, { label: string; className: string }> = {
  AVAILABLE: { label: "Can send", className: "bg-emerald-50 text-emerald-700 border-emerald-200" },
  LIMITED: { label: "Sending limited", className: "bg-amber-50 text-amber-800 border-amber-200" },
  BLOCKED: { label: "Sending blocked", className: "bg-red-50 text-red-700 border-red-200" },
};


function QualityNextSteps({ num, hasStandby }: { num: PhoneNumber; hasStandby: boolean }) {
  const [health, setHealth] = useState<MetaHealth | null>(null);
  const [failed, setFailed] = useState(false);
  const isLow = num.quality_rating === "red";

  useEffect(() => {
    let cancelled = false;
    setFailed(false);
    apiFetch<MetaHealth>(`/api/v1/numbers/${num.id}/meta-health`)
      .then((h) => { if (!cancelled) setHealth(h); })
      .catch(() => { if (!cancelled) setFailed(true); });
    return () => { cancelled = true; };
  }, [num.id, num.quality_rating]);

  const steps = [
    "Pause cold or bulk Marketing broadcasts. Message only people who opted in or chatted with you recently.",
    "Keep templates relevant and add a “Stop” quick reply, so people opt out instead of blocking.",
    ...(isLow && !hasStandby
      ? ["Add a backup number. When Meta flags a number Low, Anril moves sending to the backup number."]
      : []),
    isLow
      ? "Quality recovers as blocks stop. If it stays Low, Meta can lower your messaging limit."
      : "If blocks continue, quality drops to Low and upgrades stop.",
  ];

  const metaLines = [...(health?.quality_reasons ?? []), ...(health?.notes ?? [])];
  const sendState = health?.can_send_message ? SEND_STATE[health.can_send_message] : undefined;

  return (
    <div className={cn(
      "mt-4 rounded-xl border p-4 grid gap-4 md:grid-cols-2",
      isLow ? "border-red-200/80 bg-red-50/40" : "border-amber-200/80 bg-amber-50/40"
    )}>
      {/* Meta's own explanation, read live */}
      <div className="min-w-0 space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <ShieldAlert size={15} className={isLow ? "text-red-600" : "text-amber-600"} />
          <p className="font-label text-xs font-bold text-on-surface">What Meta says</p>
          {sendState && (
            <span className={`px-2 py-0.5 rounded-full font-label text-[10px] font-bold border ${sendState.className}`}>
              {sendState.label}
            </span>
          )}
        </div>
        {health === null && !failed ? (
          <div className="space-y-1.5" aria-label="Loading Meta details">
            <div className="h-3 w-4/5 rounded bg-surface-mid animate-pulse" />
            <div className="h-3 w-3/5 rounded bg-surface-mid animate-pulse" />
          </div>
        ) : failed ? (
          <p className="font-body text-[11px] text-on-surface-muted">
            Couldn&apos;t load Meta&apos;s details right now. Press Sync to try again.
          </p>
        ) : (
          <ul className="space-y-1.5">
            {metaLines.length === 0 && (
              <li className="font-body text-[11px] text-on-surface-muted">Meta didn&apos;t give a specific reason.</li>
            )}
            {metaLines.map((line) => (
              <li key={line} className="flex gap-2 font-body text-[11px] leading-relaxed text-on-surface">
                <span className="mt-1.5 w-1 h-1 rounded-full bg-on-surface-muted shrink-0" />
                <span>{line}</span>
              </li>
            ))}
            {health?.errors.map((err) => (
              <li key={`${err.code}`} className="flex gap-2 font-body text-[11px] leading-relaxed text-on-surface">
                <span className="mt-1.5 w-1 h-1 rounded-full bg-on-surface-muted shrink-0" />
                <span>{err.description}{err.solution ? ` — ${err.solution}` : ""}</span>
              </li>
            ))}
          </ul>
        )}
        <p className="font-body text-[10px] text-on-surface-muted leading-relaxed">
          Meta rates quality from recent blocks and reports, and doesn&apos;t say which messages caused it.
        </p>
      </div>

      {/* Our steps */}
      <div className="min-w-0 space-y-2">
        <p className="font-label text-xs font-bold text-on-surface">
          {isLow ? "Low quality · what to do next" : "Medium quality · keep it from dropping"}
        </p>
        <ol className="space-y-1.5">
          {steps.map((step, i) => (
            <li key={step} className="flex gap-2 font-body text-[11px] leading-relaxed text-on-surface">
              <span className={cn(
                "w-4 h-4 rounded-full flex items-center justify-center shrink-0 font-label text-[9px] font-bold mt-px",
                isLow ? "bg-red-100 text-red-700" : "bg-amber-100 text-amber-800"
              )}>
                {i + 1}
              </span>
              <span>{step}</span>
            </li>
          ))}
        </ol>
        <a
          href={WHATSAPP_MANAGER_URL}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-1 font-label text-[11px] font-bold text-primary hover:underline"
        >
          Open WhatsApp Manager <ExternalLink size={10} />
        </a>
      </div>
    </div>
  );
}

// ── Incidents Types & Components ─────────────────────────────────────────────

type Incident = {
  id: string;
  type: string;
  phone_number_id: string | null;
  detail: Record<string, unknown>;
  created_at: string;
};

const TYPE_LABELS: Record<string, string> = {
  quality_yellow: "Quality dropped to Medium — warning only, sending continues",
  quality_red: "Quality dropped to Low — number resting for 7 days, broadcasts stopped on it",
  failover: "Backup number promoted to main number",
  migration_sent: "Channel migration notice sent to recent leads",
  appeal_filed: "Meta policy appeal filed",
  standby_promoted: "Backup number promoted to main number",
  warm_up_complete: "Number warm-up completed — now fully active",
  number_recovered: "Number recovered — rested 7 days and Meta shows it Green",
  quality_snapshot: "Quality rating & tier synced from Meta",
  whatsapp_alert_failed: "Admin WhatsApp alert failed to send",
};

const TYPE_BADGE: Record<string, string> = {
  quality_yellow: "bg-amber-50 text-amber-700 border-amber-200",
  quality_red: "bg-red-50 text-red-700 border-red-200",
  failover: "bg-blue-50 text-blue-700 border-blue-200",
  migration_sent: "bg-primary-50 text-primary-700 border-primary-200",
  appeal_filed: "bg-orange-50 text-orange-700 border-orange-200",
  standby_promoted: "bg-blue-50 text-blue-700 border-blue-200",
  warm_up_complete: "bg-green-50 text-green-700 border-green-200",
  number_recovered: "bg-green-50 text-green-700 border-green-200",
  quality_snapshot: "bg-emerald-50 text-emerald-700 border-emerald-200",
  whatsapp_alert_failed: "bg-red-50 text-red-700 border-red-200",
};

const INCIDENTS_PAGE_SIZE = 50;

function formatTimestamp(iso: string): string {
  const d = new Date(iso);
  return formatDate(d, { short: true }) +
    ", " +
    d.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit", hour12: true });
}

function DetailExpander({ detail }: { detail: Record<string, unknown> }) {
  const [open, setOpen] = useState(false);
  const keys = Object.keys(detail);
  if (keys.length === 0) return null;
  return (
    <div className="mt-2">
      <button
        onClick={() => setOpen((v) => !v)}
        className="flex items-center gap-1 font-label text-xs text-primary hover:text-primary-dark transition-colors font-semibold"
      >
        {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        {open ? "Hide details" : "View payload details"}
      </button>
      {open && (
        <div className="mt-2 p-3.5 rounded-xl bg-surface-low border border-border/80 font-mono text-xs text-on-surface overflow-x-auto">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 mb-2 pb-2 border-b border-border/60">
            {Object.entries(detail).map(([k, v]) => (
              <div key={k} className="flex flex-col">
                <span className="text-[10px] text-on-surface-muted uppercase font-bold">{k}</span>
                <span className="font-semibold text-on-surface truncate">{typeof v === "object" ? JSON.stringify(v) : String(v)}</span>
              </div>
            ))}
          </div>
          <pre className="text-[11px] text-on-surface-muted">{JSON.stringify(detail, null, 2)}</pre>
        </div>
      )}
    </div>
  );
}

const QUALITY_DOT: Record<string, string> = {
  green: "bg-emerald-500",
  yellow: "bg-amber-500",
  red: "bg-red-500",
};

function IncidentRow({ incident }: { incident: Incident }) {
  const badgeClass = TYPE_BADGE[incident.type] ?? "bg-surface-mid text-on-surface-muted border-border";
  const label = incident.detail.message === "no_standby_available"
    ? "No healthy backup number — broadcasts paused until a number recovers or you add one"
    : TYPE_LABELS[incident.type] ?? incident.type.replace(/_/g, " ");
  const isSnapshot = incident.type === "quality_snapshot";
  const snapQuality = isSnapshot ? (incident.detail.quality_rating as string) : null;

  return (
    <div className="flex gap-4 py-4 border-b border-border/60 last:border-0 hover:bg-surface-low/50 px-3 rounded-xl transition-colors">
      <div className="flex flex-col items-center gap-1 pt-1">
        <div className="w-8 h-8 rounded-xl bg-primary-50 text-primary border border-primary-100 flex items-center justify-center shrink-0">
          {incident.type.includes("quality") ? (
            <ShieldCheck size={16} />
          ) : incident.type.includes("failover") || incident.type.includes("promoted") ? (
            <ArrowRightLeft size={16} />
          ) : (
            <Activity size={16} />
          )}
        </div>
      </div>
      <div className="flex-1 min-w-0">
        <div className="flex flex-wrap items-center gap-2 mb-1">
          <span className="font-label text-xs font-semibold text-on-surface-muted whitespace-nowrap">
            {formatTimestamp(incident.created_at)}
          </span>
          <span className={`px-2.5 py-0.5 rounded-full font-label text-[11px] font-bold border ${badgeClass}`}>
            {incident.type.replace(/_/g, " ")}
          </span>
          {isSnapshot && snapQuality && (
            <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full bg-surface-low border border-border text-xs font-medium">
              <span className={`w-2 h-2 rounded-full ${QUALITY_DOT[snapQuality] ?? "bg-surface-mid"}`} />
              <span className="font-label text-[11px] text-on-surface capitalize font-semibold">{snapQuality} Quality</span>
              {incident.detail.messaging_tier != null && (
                <span className="font-label text-[11px] text-on-surface-muted">
                  · {Number(incident.detail.messaging_tier).toLocaleString()} /day
                </span>
              )}
            </span>
          )}
        </div>
        <p className="font-body text-sm font-medium text-on-surface">{label}</p>
        {!isSnapshot && <DetailExpander detail={incident.detail} />}
      </div>
    </div>
  );
}

// ── API helpers ─────────────────────────────────────────────────────────────

const numbersApi = {
  list: () =>
    apiFetch<{ data: PhoneNumber[]; numbers_pool?: NumbersPool; jobs?: NumberJobs }>("/api/v1/numbers"),
  create: (payload: {
    provider: string;
    number: string;
    display_name: string;
    meta_phone_number_id?: string;
    api_key?: string;
  }) =>
    apiFetch<PhoneNumber>("/api/v1/numbers", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  // display_name is deliberately absent: Meta owns it (verified_name), and sync
  // overwrites whatever is in the row, so a local rename would silently revert.
  pickSender: (job: PickJob, numberId: string | null) =>
    apiFetch<{ job: PickJob; number_id: string | null }>("/api/v1/numbers/senders", {
      method: "PUT",
      body: JSON.stringify({ job, number_id: numberId }),
    }),
  update: (id: string, data: Partial<Pick<PhoneNumber, "role" | "status" | "paused_outbound">>) =>
    apiFetch<PhoneNumber>(`/api/v1/numbers/${id}`, {
      method: "PATCH",
      body: JSON.stringify(data),
    }),
  remove: (id: string) =>
    apiFetch<{ deleted: boolean }>(`/api/v1/numbers/${id}`, { method: "DELETE" }),
  syncMeta: (id: string) =>
    apiFetch<PhoneNumber>(`/api/v1/numbers/${id}/sync-meta`, { method: "POST" }),
  syncFromMeta: () =>
    apiFetch<{ data: PhoneNumber[]; numbers_pool?: NumbersPool; synced: number; failed: number }>(
      "/api/v1/numbers/sync-from-meta",
      { method: "POST" }
    ),
};

// ── Main Page Content ───────────────────────────────────────────────────────

function NumbersPageContent() {
  const { role, permissions, loading: roleLoading } = useAuthRole();
  const canViewNumbers = role === "owner" || permissions.includes("numbers.view") || permissions.includes("numbers.manage");
  const canManageNumbers = role === "owner" || permissions.includes("numbers.manage");
  const router = useRouter();
  const searchParams = useSearchParams();
  const rawTab = searchParams.get("tab");
  const activeTab = (rawTab === "activity" ? "activity" : "pool") as "pool" | "activity";

  const [numbers, setNumbers] = useState<PhoneNumber[]>([]);
  const [numbersPool, setNumbersPool] = useState<NumbersPool | null>(null);
  const [jobs, setJobs] = useState<NumberJobs | null>(null);
  const [loading, setLoading] = useState(true);

  const [copiedId, setCopiedId] = useState<string | null>(null);
  // "How limits work" (the tier guide), "Add number" steps, and on a phone the folded "Which number does what"
  const [guideOpen, setGuideOpen] = useState(false);
  const [addOpen, setAddOpen] = useState(false);
  const [jobsOpen, setJobsOpen] = useState(false);

  const [syncingId, setSyncingId] = useState<string | null>(null);
  const [syncingAll, setSyncingAll] = useState(false);
  const [pausingId, setPausingId] = useState<string | null>(null);

  // Incidents state
  const [incidents, setIncidents] = useState<Incident[]>([]);
  const [incidentOffset, setIncidentOffset] = useState(0);
  const [hasMoreIncidents, setHasMoreIncidents] = useState(true);
  const [incidentsLoading, setIncidentsLoading] = useState(true);
  const [loadingMoreIncidents, setLoadingMoreIncidents] = useState(false);

  const handleTabChange = (val: "pool" | "activity") => {
    const params = new URLSearchParams(searchParams.toString());
    params.set("tab", val);
    router.replace(`/dashboard/numbers?${params.toString()}`, { scroll: false });
  };

  async function reload() {
    const res = await numbersApi.list();
    setNumbers(res.data ?? []);
    setNumbersPool(res.numbers_pool ?? null);
    setJobs(res.jobs ?? null);
  }

  useEffect(() => {
    setLoading(true);
    numbersApi.list().then((res) => {
      setNumbers(res.data ?? []);
      setNumbersPool(res.numbers_pool ?? null);
      setJobs(res.jobs ?? null);
      setLoading(false);
    }).catch(() => setLoading(false));
  }, []);

  const fetchIncidents = useCallback(async (currentOffset: number, append: boolean) => {
    try {
      const result = await apiFetch<{ data: Incident[] }>(
        `/api/v1/incidents/?limit=${INCIDENTS_PAGE_SIZE}&offset=${currentOffset}`
      );
      const rows = result.data ?? [];
      setIncidents((prev) => (append ? [...prev, ...rows] : rows));
      setHasMoreIncidents(rows.length === INCIDENTS_PAGE_SIZE);
    } catch {
      // silent — keep stale data visible
    }
  }, []);

  useEffect(() => {
    if (activeTab === "activity") {
      setIncidentsLoading(true);
      fetchIncidents(0, false).finally(() => setIncidentsLoading(false));
    }
  }, [activeTab, fetchIncidents]);

  const refreshIncidents = useCallback(() => {
    if (activeTab === "activity") {
      fetchIncidents(0, false);
    }
  }, [activeTab, fetchIncidents]);

  usePolling(refreshIncidents, 30_000);

  async function handleLoadMoreIncidents() {
    const nextOffset = incidentOffset + INCIDENTS_PAGE_SIZE;
    setLoadingMoreIncidents(true);
    await fetchIncidents(nextOffset, true);
    setIncidentOffset(nextOffset);
    setLoadingMoreIncidents(false);
  }

  const handleCopyNumber = (id: string, phone: string) => {
    navigator.clipboard.writeText(phone);
    setCopiedId(id);
    toast.success("Phone number copied to clipboard");
    setTimeout(() => setCopiedId(null), 2000);
  };

  // Derived metrics
  const activeCount = numbers.filter((n) => n.status === "active").length;
  const visible = useMemo(() => numbers.filter((n) => n.status !== "archived"), [numbers]);

  const totalPoolLimit = numbersPool?.limit ?? 5;
  const freeSlots = Math.max(totalPoolLimit - visible.length, 0);
  const primaryNumber = visible.find((n) => n.role === "primary");
  // A standby that can take over sending: already live or warming, not Red, not paused or locked.
  const hasReadyStandby = visible.some(
    (n) =>
      n.role === "standby" &&
      (n.health?.state === "active" || n.health?.state === "warming") &&
      n.quality_rating !== "red" &&
      !n.paused_outbound &&
      !n.locked
  );
  const broadcastsPaused = primaryNumber?.health?.state === "resting" && !hasReadyStandby;
  // Meta's one limit for the whole business (shared by every number) and what
  // the last 24 hours used of it, counted the way Meta counts.
  const totalDailySends = numbersPool?.meta_sent_24h ?? 0;
  const totalDailyCapacity = numbersPool?.meta_limit ?? 0;
  const pickedJobs = Object.values(jobs?.picks ?? {}).filter(Boolean).length;
  const jobsSummary = pickedJobs === 0 ? "All jobs on Automatic" : `${pickedJobs} job${pickedJobs === 1 ? "" : "s"} on a picked number`;

  if (roleLoading) {
    return (
      <div className="flex items-center justify-center min-h-[400px]">
        <Loader2 size={24} className="animate-spin text-primary" />
      </div>
    );
  }

  if (!canViewNumbers) {
    return (
      <div className="text-center py-20">
        <p className="text-on-surface-muted font-body">
          You do not have access to the numbers pool.
        </p>
      </div>
    );
  }

  async function handleSetPrimary(id: string) {
    if (!canManageNumbers) return;
    try {
      await numbersApi.update(id, { role: "primary" });
      await reload();
      toast.success("Set as main number");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Update failed");
    }
  }

  async function handleTogglePause(num: PhoneNumber) {
    if (!canManageNumbers) return;
    setPausingId(num.id);
    try {
      await numbersApi.update(num.id, { paused_outbound: !num.paused_outbound });
      await reload();
      toast.success(num.paused_outbound ? "Outbound messaging resumed" : "Outbound messaging paused");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Update failed");
    } finally {
      setPausingId(null);
    }
  }

  async function handleSyncMeta(id: string) {
    if (!canManageNumbers) return;
    setSyncingId(id);
    try {
      await numbersApi.syncMeta(id);
      await reload();
      toast.success("Synced from Meta");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Sync failed");
    } finally {
      setSyncingId(null);
    }
  }

  async function handleSyncAllMeta() {
    if (!canManageNumbers) return;
    setSyncingAll(true);
    try {
      const res = await numbersApi.syncFromMeta();
      setNumbers(res.data ?? []);
      setNumbersPool(res.numbers_pool ?? null);
      if (res.failed === 0) {
        toast.success(`Synced ${res.synced} number${res.synced === 1 ? "" : "s"} from Meta`);
      } else if (res.synced > 0) {
        toast.success(`Synced ${res.synced} numbers, ${res.failed} failed`);
      } else {
        toast.error("Failed to sync numbers from Meta");
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Sync failed");
    } finally {
      setSyncingAll(false);
    }
  }

  async function handleDelete(id: string) {
    if (!canManageNumbers) return;
    if (!confirm("Delete this number? It will no longer send or receive messages.")) return;
    try {
      await numbersApi.remove(id);
      await reload();
      toast.success("Number removed from pool");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Delete failed");
    }
  }

  return (
    <div>
      {/* Mobile Tab Fallback */}
      <div className="p-1 bg-[#e2e8f0]/60 rounded-2xl flex gap-1 self-start w-fit md:hidden mb-4">
        <button
          onClick={() => handleTabChange("pool")}
          className={cn(
            "h-8 px-3 rounded-xl font-label text-xs font-bold transition-all",
            activeTab === "pool"
              ? "bg-white text-primary shadow-sm"
              : "text-[#475569] hover:text-[#13284A]"
          )}
        >
          Active Pool
        </button>
        <button
          onClick={() => handleTabChange("activity")}
          className={cn(
            "h-8 px-3 rounded-xl font-label text-xs font-bold transition-all",
            activeTab === "activity"
              ? "bg-white text-primary shadow-sm"
              : "text-[#475569] hover:text-[#13284A]"
          )}
        >
          Activity Log
        </button>
      </div>

      <div className="space-y-3.5">
        {activeTab === "pool" ? (
          <>
          {/* Action bar: the page title and tabs are in the app header above */}
          <div className="flex flex-wrap items-center justify-between gap-3">
            <span className="inline-flex min-w-0 items-center gap-1.5 rounded-full border border-border/80 bg-white px-3 py-1 font-label text-xs font-semibold text-on-surface-muted">
              Portfolio
              <span className="truncate font-bold text-on-surface">{numbersPool?.portfolio_name || "Not synced yet"}</span>
            </span>
            <span className="font-label text-xs text-on-surface-muted sm:mr-auto">
              {visible.length} of {totalPoolLimit} numbers in your plan
            </span>
            {canManageNumbers && (
              <div className="ml-auto flex items-center gap-2">
                <button
                  onClick={handleSyncAllMeta}
                  disabled={syncingAll}
                  aria-label="Sync from Meta"
                  title="Find and sync every number on your connected WhatsApp Business account"
                  className="inline-flex h-9 items-center gap-2 rounded-xl border border-border bg-white px-3 font-label text-xs font-bold text-on-surface shadow-2xs transition-colors hover:bg-surface-low disabled:opacity-50 md:px-3.5"
                >
                  <RefreshCw size={13} className={syncingAll ? "animate-spin" : ""} aria-hidden="true" />
                  <span className="hidden sm:inline">{syncingAll ? "Syncing…" : "Sync from Meta"}</span>
                </button>
                <button
                  onClick={() => setAddOpen((v) => !v)}
                  aria-expanded={addOpen}
                  className="inline-flex h-9 items-center gap-1.5 rounded-xl bg-primary px-3.5 font-label text-xs font-bold text-white shadow-sm transition-colors hover:bg-primary-dark"
                >
                  <Plus size={14} aria-hidden="true" />
                  Add number<span className="hidden font-semibold text-white/80 sm:inline">&nbsp;·&nbsp;{freeSlots} free</span>
                </button>
              </div>
            )}
          </div>

          {addOpen && (
            <div className="flex flex-wrap items-start justify-between gap-4 rounded-2xl border border-primary-100 bg-primary-50/60 p-4 font-body text-xs text-on-surface">
              {freeSlots > 0 ? (
                <ol className="list-decimal space-y-1 pl-4">
                  <li>Add the number in WhatsApp Manager and verify it with the code Meta sends.</li>
                  <li>Press Sync from Meta. It shows up here as a backup number.</li>
                </ol>
              ) : (
                <p>Your plan has room for {totalPoolLimit} numbers and all are in use. Upgrade for more, or remove one first.</p>
              )}
              <div className="flex flex-wrap items-center gap-3">
                {freeSlots > 0 ? (
                  <a href={WHATSAPP_MANAGER_URL} target="_blank" rel="noopener noreferrer"
                    className="inline-flex items-center gap-1 font-label text-xs font-bold text-primary hover:underline">
                    Open WhatsApp Manager <ExternalLink size={11} aria-hidden="true" />
                  </a>
                ) : (
                  <Link href="/dashboard/subscriptions" className="font-label text-xs font-bold text-primary hover:underline">Upgrade</Link>
                )}
                <button onClick={() => setAddOpen(false)} aria-label="Close" className="text-on-surface-muted hover:text-on-surface">
                  <X size={14} />
                </button>
              </div>
            </div>
          )}

          <LimitPanel
            sent={totalDailySends}
            limit={numbersPool?.meta_limit ?? null}
            hourly={numbersPool?.hourly ?? null}
            numbers={visible.filter((n) => !n.locked && n.health?.state !== "meta_pending")}
            canSync={canManageNumbers}
            syncing={syncingAll}
            onSync={handleSyncAllMeta}
            onShowGuide={() => setGuideOpen(true)}
          />

          {guideOpen && (
            <TierGuide onClose={() => setGuideOpen(false)} />
          )}

          {/* Wide screens: numbers on the left, "Which number does what" on the right; below them otherwise. */}
          <div className="grid gap-4 md:gap-6 2xl:grid-cols-[minmax(0,1fr)_340px] 2xl:items-start">
            <SenderNumbers
              numbers={visible}
              jobs={jobs}
              loading={loading}
              sharedLimit={totalDailyCapacity}
              broadcastsPaused={broadcastsPaused}
              syncingAll={syncingAll}
              onSyncAll={handleSyncAllMeta}
              qualitySteps={(num) => <QualityNextSteps num={num} hasStandby={hasReadyStandby} />}
              actions={{
                canManage: canManageNumbers,
                activeCount,
                syncingId,
                pausingId,
                copiedId,
                onSync: handleSyncMeta,
                onTogglePause: handleTogglePause,
                onSetPrimary: handleSetPrimary,
                onDelete: handleDelete,
                onCopy: handleCopyNumber,
              }}
            />

            {!loading && visible.length > 0 && (
              <div className="min-w-0 2xl:sticky 2xl:top-4">
                {/* Phone: one row that opens the three picks */}
                <button
                  onClick={() => setJobsOpen((v) => !v)}
                  aria-expanded={jobsOpen}
                  className={cn(
                    "flex w-full items-center gap-3 rounded-2xl bg-surface px-4 py-3.5 text-left shadow-card ring-1 ring-[#c4c7c7]/15 md:hidden",
                    jobsOpen && "mb-3"
                  )}
                >
                  <span className="min-w-0 flex-1">
                    <span className="block font-display text-sm font-bold text-on-surface">Which number does what</span>
                    <span className="block font-body text-xs text-on-surface-muted">{jobsSummary}</span>
                  </span>
                  {jobsOpen ? <ChevronUp size={16} className="text-on-surface-muted" /> : <ChevronDown size={16} className="text-on-surface-muted" />}
                </button>
                <div className={cn(!jobsOpen && "hidden md:block")}>
                  <NumberJobsPanel
                    jobs={jobs}
                    numbers={visible}
                    canManage={canManageNumbers}
                    onPick={async (job, numberId) => {
                      try {
                        await numbersApi.pickSender(job, numberId);
                        await reload();
                        toast.success(numberId ? "Saved. That number sends this from now on." : "Saved. Back to Automatic.");
                      } catch (err) {
                        toast.error(err instanceof Error ? err.message : "Couldn't save the number");
                      }
                    }}
                  />
                </div>
              </div>
            )}
          </div>
        </>
      ) : (
        /* ── Activity Log Tab ──────────────────────────────────────────────── */
        <div className="bg-surface rounded-card p-6 md:p-8 shadow-card ring-1 ring-[#c4c7c7]/15 space-y-6">
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4 pb-4 border-b border-border/70">
            <div>
              <h2 className="font-display text-xl font-bold text-on-surface">Pool Activity & Incidents</h2>
              <p className="font-body text-xs text-on-surface-muted mt-0.5">
                Audit trail of Meta quality adjustments, backup number switches, and tier changes.
              </p>
            </div>

            <div className="flex items-center gap-3">
              <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-emerald-50 text-emerald-700 font-label text-xs font-semibold border border-emerald-200/70">
                <span className="w-2 h-2 rounded-full bg-emerald-500 animate-pulse" />
                Live: Polling every 30s
              </span>

              {canManageNumbers && (
                <button
                  onClick={async () => {
                    await handleSyncAllMeta();
                    setIncidentsLoading(true);
                    await fetchIncidents(0, false);
                    setIncidentOffset(0);
                    setIncidentsLoading(false);
                  }}
                  disabled={syncingAll}
                  className="flex items-center gap-1.5 px-3 py-1.5 bg-white border border-border text-on-surface hover:text-primary hover:border-primary/40 rounded-xl font-label text-xs font-bold transition-all shadow-2xs disabled:opacity-50"
                  title="Discover and sync every number on your connected Meta WhatsApp account"
                >
                  <RefreshCw size={12} className={syncingAll ? "animate-spin" : ""} />
                  {syncingAll ? "Syncing…" : "Sync from Meta"}
                </button>
              )}
            </div>
          </div>

          {incidentsLoading ? (
            <div className="py-16 text-center space-y-3">
              <Loader2 size={24} className="animate-spin text-primary mx-auto" />
              <p className="font-body text-sm text-on-surface-muted">Loading activity log…</p>
            </div>
          ) : incidents.length === 0 ? (
            <div className="py-20 text-center max-w-sm mx-auto space-y-3">
              <div className="w-12 h-12 rounded-2xl bg-emerald-50 text-emerald-600 border border-emerald-100 flex items-center justify-center mx-auto">
                <ShieldCheck size={24} />
              </div>
              <h3 className="font-display text-base font-bold text-on-surface">No incidents recorded</h3>
              <p className="font-body text-xs text-on-surface-muted leading-relaxed">
                All numbers are operating normally with stable Meta quality ratings.
              </p>
            </div>
          ) : (
            <div>
              <div className="divide-y divide-border/60">
                {incidents.map((incident) => (
                  <IncidentRow key={incident.id} incident={incident} />
                ))}
              </div>

              {hasMoreIncidents && (
                <div className="pt-6 text-center">
                  <button
                    onClick={handleLoadMoreIncidents}
                    disabled={loadingMoreIncidents}
                    className="px-5 py-2.5 bg-surface-low border border-border hover:border-border-subtle rounded-xl font-label text-xs font-bold text-on-surface hover:bg-surface-mid transition-all shadow-2xs disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    {loadingMoreIncidents ? "Loading more incidents…" : "Load older events"}
                  </button>
                </div>
              )}
            </div>
          )}
        </div>
      )}
      </div>
    </div>
  );
}

export default function NumbersPage() {
  return (
    <Suspense fallback={
      <div className="space-y-3.5">
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4 animate-pulse">
          {[1, 2, 3, 4].map((i) => (
            <div key={i} className="h-28 bg-surface-mid/60 rounded-2xl"></div>
          ))}
        </div>
        <div className="h-48 bg-surface-mid/60 rounded-2xl animate-pulse"></div>
        <div className="h-64 bg-surface-mid/60 rounded-2xl animate-pulse"></div>
      </div>
    }>
      <NumbersPageContent />
    </Suspense>
  );
}
