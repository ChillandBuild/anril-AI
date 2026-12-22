"use client";
import { useEffect, useState } from "react";
import { Upload, Phone, PhoneCall, Calendar, StickyNote, Hash, Clock } from "lucide-react";
import { API_URL, getAuthHeaders } from "@/lib/api";
import { Pagination } from "@/components/ui/Pagination";
import { StatCard } from "../components/stat-card";
import { SkeletonCard, SkeletonTable } from "../components/skeleton";

async function apiFetch<T>(path: string): Promise<T> {
  const auth = await getAuthHeaders();
  const res = await fetch(`${API_URL}${path}`, {
    headers: { "Content-Type": "application/json", ...auth },
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error((body as { detail?: string }).detail || "Request failed");
  }
  return res.json() as Promise<T>;
}

function relTime(iso: string): string {
  const diff = Date.now() - new Date(iso).getTime();
  const s = Math.abs(diff) / 1000;
  if (s < 60) return `${Math.round(s)}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}

/* ---------- Upload ---------- */

interface UploadBatch {
  id: string;
  file_name: string;
  lead_count: number;
  created_at: string;
  status: string;
}

interface UploadData {
  total_batches: number;
  batches: UploadBatch[];
}

function UploadSection({ tenantId }: { tenantId: string }) {
  const [data, setData] = useState<UploadData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setLoading(true);
    apiFetch<UploadData>(`/api/v1/operator/clients/${tenantId}/dashboard/telecalling?section=upload`)
      .then(setData)
      .catch((e) => setError(e instanceof Error ? e.message : "Failed to load"))
      .finally(() => setLoading(false));
  }, [tenantId]);

  if (loading) return <div className="space-y-4"><div className="grid grid-cols-2 gap-4"><SkeletonCard /><SkeletonCard /></div><SkeletonTable /></div>;
  if (error) return <div className="p-4 bg-red-50 border border-danger/20 rounded-xl text-sm text-danger">{error}</div>;
  if (!data) return null;

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 gap-4">
        <StatCard icon={<Upload size={18} />} label="Total Batches" value={data.total_batches} />
      </div>
      {data.batches.length === 0 ? (
        <div className="flex flex-col items-center justify-center py-16 text-ink-muted">
          <Upload size={40} className="mb-3 opacity-40" />
          <p className="text-sm">No upload batches</p>
        </div>
      ) : (
        <div className="bg-white rounded-card border border-border overflow-hidden shadow-sm">
          <table className="w-full text-sm">
            <thead>
              <tr className="bg-surface-mid text-ink-secondary uppercase text-xs">
                <th className="text-left px-4 py-3 font-medium">Filename</th>
                <th className="text-left px-4 py-3 font-medium">Leads</th>
                <th className="text-left px-4 py-3 font-medium">Date</th>
                <th className="text-left px-4 py-3 font-medium">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-subtle">
              {data.batches.map((b) => (
                <tr key={b.id} className="hover:bg-surface-mid/50 transition-colors">
                  <td className="px-4 py-3 font-medium text-ink">{b.file_name}</td>
                  <td className="px-4 py-3 text-ink-secondary">{b.lead_count}</td>
                  <td className="px-4 py-3 text-ink-muted text-xs">{relTime(b.created_at)}</td>
                  <td className="px-4 py-3">
                    <span className={`px-2 py-0.5 rounded-full text-xs font-medium ${
                      b.status === "completed" ? "bg-green-50 text-success" :
                      b.status === "processing" ? "bg-amber-50 text-warning" :
                      "bg-surface-mid text-ink-muted"
                    }`}>{b.status}</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/* ---------- Dialer ---------- */

interface CallRow {
  id: string;
  created_at: string;
  lead_name: string | null;
  lead_phone: string | null;
  caller_name: string | null;
  talk_seconds: number | null;
  answered: boolean;
  result: string | null;
  note: string | null;
  callback_at: string | null;
}

interface DialerData {
  from_date: string;
  to_date: string;
  summary: { total: number; answered: number; connect_rate: number; two_min_plus: number; no_result: number };
  page: number;
  page_size: number;
  recent_calls: CallRow[];
}

type DayFilter = "today" | "date" | "range";

const DAY_FILTERS: { key: DayFilter; label: string }[] = [
  { key: "today", label: "Today" },
  { key: "date", label: "One date" },
  { key: "range", label: "Date range" },
];

// Days and times on this screen are Indian time, whatever the browser is set to.
const istToday = () => new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
const istTime = (iso: string) =>
  new Date(iso).toLocaleString("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });

const DATE_INPUT = "rounded-md border border-border px-2 py-1 text-xs font-mono focus:border-primary focus:outline-none";

function DialerSection({ tenantId }: { tenantId: string }) {
  const [filter, setFilter] = useState<DayFilter>("today");
  const [fromDate, setFromDate] = useState(istToday);
  const [toDate, setToDate] = useState(istToday);
  const [page, setPage] = useState(1);
  const [data, setData] = useState<DialerData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const from = filter === "today" ? "" : fromDate;
  const to = filter === "today" ? "" : filter === "date" ? fromDate : toDate;

  useEffect(() => {
    let stale = false;
    const query = new URLSearchParams({ section: "dialer", page: String(page) });
    if (from) {
      query.set("from_date", from);
      query.set("to_date", to);
    }
    setLoading(true);
    setError(null);
    apiFetch<DialerData>(`/api/v1/operator/clients/${tenantId}/dashboard/telecalling?${query}`)
      .then((d) => { if (!stale) setData(d); })
      .catch((e) => { if (!stale) setError(e instanceof Error ? e.message : "Failed to load"); })
      .finally(() => { if (!stale) setLoading(false); });
    return () => { stale = true; };
  }, [tenantId, filter, from, to, page]);

  const pick = (change: () => void) => { change(); setPage(1); };
  const summary = data?.summary;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center gap-2">
        {DAY_FILTERS.map((f) => (
          <button
            key={f.key}
            type="button"
            aria-pressed={filter === f.key}
            onClick={() => pick(() => setFilter(f.key))}
            className={`rounded-full border px-3 py-1 text-xs font-medium transition-colors ${
              filter === f.key ? "border-primary bg-primary text-white" : "border-border text-ink-secondary hover:border-primary"
            }`}
          >
            {f.label}
          </button>
        ))}
        {filter !== "today" && (
          <input
            type="date"
            aria-label={filter === "date" ? "Date" : "From date"}
            value={fromDate}
            max={filter === "range" ? toDate : istToday()}
            onChange={(e) => e.target.value && pick(() => setFromDate(e.target.value))}
            className={DATE_INPUT}
          />
        )}
        {filter === "range" && (
          <>
            <span className="text-xs text-ink-muted">to</span>
            <input
              type="date"
              aria-label="To date"
              value={toDate}
              min={fromDate}
              max={istToday()}
              onChange={(e) => e.target.value && pick(() => setToDate(e.target.value))}
              className={DATE_INPUT}
            />
          </>
        )}
      </div>

      {error ? (
        <div className="p-4 bg-red-50 border border-danger/20 rounded-xl text-sm text-danger">{error}</div>
      ) : loading || !data || !summary ? (
        <div className="space-y-4"><SkeletonCard /><SkeletonTable /></div>
      ) : (
        <>
          <div className="grid grid-cols-2 gap-4 md:grid-cols-3 xl:grid-cols-5">
            <StatCard icon={<Phone size={18} />} label="Total Calls" value={summary.total} />
            <StatCard icon={<PhoneCall size={18} />} label="Answered" value={summary.answered} />
            <StatCard icon={<Hash size={18} />} label="Connect Rate" value={`${summary.connect_rate}%`} />
            <StatCard icon={<Clock size={18} />} label="2 Min Or More" value={summary.two_min_plus} />
            <StatCard icon={<StickyNote size={18} />} label="No Result Marked" value={summary.no_result} />
          </div>
          {data.recent_calls.length === 0 ? (
            <div className="flex flex-col items-center justify-center py-16 text-ink-muted">
              <Phone size={40} className="mb-3 opacity-40" />
              <p className="text-sm">No calls on {filter === "range" ? "these dates" : "this day"}</p>
            </div>
          ) : (
            <div className="bg-white rounded-card border border-border overflow-hidden shadow-sm">
              <div className="overflow-x-auto">
                <table className="w-full min-w-[860px] text-sm">
                  <thead>
                    <tr className="bg-surface-mid text-ink-secondary uppercase text-xs">
                      {["Time", "Lead", "Caller", "Talk (sec)", "Answered", "Result", "Note", "Callback"].map((h) => (
                        <th key={h} className="text-left px-4 py-3 font-medium">{h}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border-subtle">
                    {data.recent_calls.map((c) => (
                      <tr key={c.id} className="align-top hover:bg-surface-mid/50 transition-colors">
                        <td className="px-4 py-3 text-xs text-ink-muted whitespace-nowrap">{istTime(c.created_at)}</td>
                        <td className="px-4 py-3">
                          <div className="font-medium text-ink">{c.lead_name || "—"}</div>
                          <div className="text-xs font-mono text-ink-muted">{c.lead_phone}</div>
                        </td>
                        <td className="px-4 py-3 text-ink-secondary">{c.caller_name || "—"}</td>
                        <td className="px-4 py-3 text-xs font-mono text-ink-secondary">{c.talk_seconds ?? "—"}</td>
                        <td className="px-4 py-3">
                          <span className={`px-2 py-0.5 rounded-full text-xs font-medium ${c.answered ? "bg-green-50 text-success" : "bg-amber-50 text-warning"}`}>
                            {c.answered ? "Yes" : "No"}
                          </span>
                        </td>
                        <td className="px-4 py-3 text-ink-secondary">{c.result || "—"}</td>
                        <td className="px-4 py-3 text-xs text-ink-secondary">
                          <div className="w-[200px] whitespace-pre-wrap break-words">{c.note || "—"}</div>
                        </td>
                        <td className="px-4 py-3 text-xs text-ink-muted whitespace-nowrap">{c.callback_at ? istTime(c.callback_at) : "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <Pagination page={data.page} total={summary.total} pageSize={data.page_size} noun="calls" onPageChange={setPage} />
            </div>
          )}
        </>
      )}
    </div>
  );
}

/* ---------- Scheduled ---------- */

interface ScheduledRow {
  id: string;
  lead_id: string | null;
  scheduled_for: string;
  cadence: string | null;
}

interface ScheduledData {
  pending_count: number;
  scheduled: ScheduledRow[];
}

function ScheduledSection({ tenantId }: { tenantId: string }) {
  const [data, setData] = useState<ScheduledData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setLoading(true);
    apiFetch<ScheduledData>(`/api/v1/operator/clients/${tenantId}/dashboard/telecalling?section=scheduled`)
      .then(setData)
      .catch((e) => setError(e instanceof Error ? e.message : "Failed to load"))
      .finally(() => setLoading(false));
  }, [tenantId]);

  if (loading) return <div className="space-y-4"><SkeletonCard /><SkeletonTable /></div>;
  if (error) return <div className="p-4 bg-red-50 border border-danger/20 rounded-xl text-sm text-danger">{error}</div>;
  if (!data) return null;

  return (
    <div className="space-y-6">
      <StatCard icon={<Clock size={18} />} label="Pending Callbacks" value={data.pending_count} />
      {data.scheduled.length === 0 ? (
        <div className="flex flex-col items-center justify-center py-16 text-ink-muted">
          <Calendar size={40} className="mb-3 opacity-40" />
          <p className="text-sm">No scheduled calls</p>
        </div>
      ) : (
        <div className="bg-white rounded-card border border-border overflow-hidden shadow-sm">
          <table className="w-full text-sm">
            <thead>
              <tr className="bg-surface-mid text-ink-secondary uppercase text-xs">
                <th className="text-left px-4 py-3 font-medium">Lead</th>
                <th className="text-left px-4 py-3 font-medium">Type</th>
                <th className="text-left px-4 py-3 font-medium">Scheduled For</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-subtle">
              {data.scheduled.map((r) => (
                <tr key={r.id} className="hover:bg-surface-mid/50 transition-colors">
                  <td className="px-4 py-3 font-medium text-ink font-mono text-xs">{r.lead_id?.slice(0, 8) || "—"}</td>
                  <td className="px-4 py-3 text-ink-secondary">{r.cadence || "callback"}</td>
                  <td className="px-4 py-3 text-ink-muted text-xs">
                    {new Date(r.scheduled_for).toLocaleString("en-IN", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" })}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/* ---------- Notes ---------- */

interface NoteRow {
  id: string;
  lead_id: string | null;
  author_name: string | null;
  note: string;
  created_at: string;
}

interface NotesData {
  total_notes: number;
  notes: NoteRow[];
}

function NotesSection({ tenantId }: { tenantId: string }) {
  const [data, setData] = useState<NotesData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setLoading(true);
    apiFetch<NotesData>(`/api/v1/operator/clients/${tenantId}/dashboard/telecalling?section=notes`)
      .then(setData)
      .catch((e) => setError(e instanceof Error ? e.message : "Failed to load"))
      .finally(() => setLoading(false));
  }, [tenantId]);

  if (loading) return <div className="space-y-4"><SkeletonCard /><SkeletonTable /></div>;
  if (error) return <div className="p-4 bg-red-50 border border-danger/20 rounded-xl text-sm text-danger">{error}</div>;
  if (!data) return null;

  return (
    <div className="space-y-6">
      <StatCard icon={<StickyNote size={18} />} label="Total Notes" value={data.total_notes} />
      {data.notes.length === 0 ? (
        <div className="flex flex-col items-center justify-center py-16 text-ink-muted">
          <StickyNote size={40} className="mb-3 opacity-40" />
          <p className="text-sm">No call notes</p>
        </div>
      ) : (
        <div className="bg-white rounded-card border border-border overflow-hidden shadow-sm">
          <table className="w-full text-sm">
            <thead>
              <tr className="bg-surface-mid text-ink-secondary uppercase text-xs">
                <th className="text-left px-4 py-3 font-medium">Lead</th>
                <th className="text-left px-4 py-3 font-medium">Author</th>
                <th className="text-left px-4 py-3 font-medium">Note</th>
                <th className="text-left px-4 py-3 font-medium">Date</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-subtle">
              {data.notes.map((n) => (
                <tr key={n.id} className="hover:bg-surface-mid/50 transition-colors">
                  <td className="px-4 py-3 font-medium text-ink font-mono text-xs">{n.lead_id?.slice(0, 8) || "—"}</td>
                  <td className="px-4 py-3 text-ink-secondary">{n.author_name || "—"}</td>
                  <td className="px-4 py-3 text-ink-secondary truncate max-w-[240px]">
                    {(n.note || "").length > 80 ? n.note.slice(0, 80) + "..." : n.note}
                  </td>
                  <td className="px-4 py-3 text-ink-muted text-xs">{relTime(n.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/* ---------- Main TelecallingView ---------- */

export function TelecallingView({ tenantId, subSection }: { tenantId: string; subSection: "upload" | "dialer" | "scheduled" | "notes" }) {
  switch (subSection) {
    case "upload": return <UploadSection tenantId={tenantId} />;
    case "dialer": return <DialerSection tenantId={tenantId} />;
    case "scheduled": return <ScheduledSection tenantId={tenantId} />;
    case "notes": return <NotesSection tenantId={tenantId} />;
  }
}
