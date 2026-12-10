"use client";
import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { Select } from "@/components/ui/Select";
import { Download, RefreshCw, ArrowRight, ClipboardList } from "lucide-react";
import { api, Caller, AssignmentLogEntry, AssignmentLogSummary } from "@/lib/api";
import { timeAgo } from "@/lib/utils";
import { leadLabelOr, leadSubLabel } from "@/lib/leadLabel";
import { PAGE_SIZE } from "@/lib/pagination";
import { Pagination } from "@/components/ui/Pagination";
import { useAuthRole } from "../../contexts/AuthRoleContext";
import { assignmentReasonLabel } from "../lib/assignmentReason";
import { MobileRecordCard, MobileRecordHeader } from "@/components/MobileRecord";

const SEGMENT_LABEL: Record<string, string> = { A: "Hot", B: "Warm", C: "Cold", D: "Not interested" };
const SEGMENT_STYLE: Record<string, string> = {
  A: "bg-red-50 text-red-600 border-red-200",
  B: "bg-amber-50 text-amber-600 border-amber-200",
  C: "bg-sky-50 text-sky-600 border-sky-200",
  D: "bg-gray-100 text-gray-500 border-gray-200",
};


/** An entry's customer in the shape the shared name lines read. */
function asLead(e: AssignmentLogEntry) {
  return { name: e.lead_name, phone: e.lead_phone, wa_username: e.lead_username, wa_user_id: e.lead_wa_user_id };
}

export default function AssignmentLog({ callers }: { callers: Caller[] }) {
  const [entries, setEntries] = useState<AssignmentLogEntry[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [exporting, setExporting] = useState(false);
  const [summary, setSummary] = useState<AssignmentLogSummary | null>(null);

  const [callerFilter, setCallerFilter] = useState("");
  const [segmentFilter, setSegmentFilter] = useState("");
  const [fromDay, setFromDay] = useState("");
  const [toDay, setToDay] = useState("");
  const [byHand, setByHand] = useState(false);
  const { role, permissions } = useAuthRole();
  const canDownload = role === "owner" || permissions.includes("leads.download");
  // A day is an Indian day: 12 am to 11:59 pm IST.
  const dateParams = {
    from_date: fromDay ? `${fromDay}T00:00:00+05:30` : undefined,
    to_date: toDay ? `${toDay}T23:59:59.999+05:30` : undefined,
  };

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.assignmentLog.list({
        page,
        limit: PAGE_SIZE,
        caller_id: callerFilter || undefined,
        segment: segmentFilter || undefined,
        by_hand: byHand || undefined,
        from_date: fromDay ? `${fromDay}T00:00:00+05:30` : undefined,
        to_date: toDay ? `${toDay}T23:59:59.999+05:30` : undefined,
      });
      setEntries(Array.isArray(res.data) ? res.data : []);
      setTotal(res.meta?.total || 0);
    } catch {
      toast.error("Failed to load assignment log");
    } finally {
      setLoading(false);
    }
  }, [page, callerFilter, segmentFilter, byHand, fromDay, toDay]);

  useEffect(() => { load(); }, [load]);
  useEffect(() => { api.assignmentLog.summary().then(setSummary).catch(() => {}); }, []);

  async function handleExport() {
    setExporting(true);
    try {
      await api.assignmentLog.exportCsv({ caller_id: callerFilter || undefined, segment: segmentFilter || undefined, by_hand: byHand || undefined, ...dateParams });
    } catch {
      toast.error("Could not prepare the download. Try again.");
    } finally {
      setExporting(false);
    }
  }

  const callerSummaryRows = summary
    ? Object.entries(summary.by_caller).map(([id, value]) => (
        typeof value === "number"
          ? { id, name: id, count: value }
          : { id, name: value.caller_name || id, count: value.count || 0 }
      ))
    : [];

  return (
    <div>
      {/* Summary cards */}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-4 mb-6">
        <div className="bg-surface rounded-card p-5 shadow-card ring-1 ring-[#c4c7c7]/15">
          <div className="p-2 rounded-xl bg-primary/10 w-fit mb-2"><ClipboardList size={16} className="text-primary" /></div>
          <span className="font-display text-3xl font-bold text-on-surface">{summary?.assigned_today ?? "—"}</span>
          <span className="block font-label text-xs text-on-surface-muted mt-1">Assigned Today</span>
        </div>
        <div className="bg-surface rounded-card p-5 shadow-card ring-1 ring-[#c4c7c7]/15">
          <span className="block font-label text-[10px] uppercase tracking-widest text-on-surface-muted mb-2">By Caller (today)</span>
          <div className="space-y-1">
            {callerSummaryRows.length > 0
              ? callerSummaryRows.slice(0, 4).map((row) => (
                  <div key={row.id} className="flex justify-between gap-3 font-body text-sm">
                    <span className="truncate text-on-surface">{row.name}</span>
                    <span className="font-semibold text-on-surface">{row.count}</span>
                  </div>
                ))
              : <span className="font-body text-sm text-on-surface-muted">{summary ? "No assignments yet" : "—"}</span>}
          </div>
        </div>
        <div className="bg-surface rounded-card p-5 shadow-card ring-1 ring-[#c4c7c7]/15">
          <span className="block font-label text-[10px] uppercase tracking-widest text-on-surface-muted mb-2">By Segment (today)</span>
          <div className="flex flex-wrap gap-2">
            {summary && Object.keys(summary.by_segment).length > 0
              ? Object.entries(summary.by_segment).map(([seg, n]) => (
                  <span key={seg} className={`px-2 py-1 rounded-lg border font-label text-xs font-semibold ${SEGMENT_STYLE[seg] || SEGMENT_STYLE.C}`}>
                    {SEGMENT_LABEL[seg] || seg}: {n}
                  </span>
                ))
              : <span className="font-body text-sm text-on-surface-muted">{summary ? "No assignments yet" : "—"}</span>}
          </div>
        </div>
      </div>

      {/* Filters + export */}
      <div className="mb-3 flex flex-wrap items-end gap-2.5 rounded-2xl border border-surface-mid/80 bg-white/95 p-3 shadow-sm">
        <div className="w-full sm:w-[170px]">
          <label className="mb-1 block font-label text-[9px] font-bold uppercase tracking-wider text-on-surface-muted">Caller</label>
          <Select
            size="sm"
            aria-label="Caller"
            className="h-9"
            value={callerFilter}
            onChange={(v) => { setPage(1); setCallerFilter(v); }}
            options={[{ value: "", label: "All callers" }, ...callers.map((c) => ({ value: c.id, label: c.name }))]}
          />
        </div>
        <div className="w-full sm:w-[160px]">
          <label className="mb-1 block font-label text-[9px] font-bold uppercase tracking-wider text-on-surface-muted">Segment</label>
          <Select
            size="sm"
            aria-label="Segment"
            className="h-9"
            value={segmentFilter}
            onChange={(v) => { setPage(1); setSegmentFilter(v); }}
            options={[
              { value: "", label: "All segments" },
              { value: "A", label: "Hot" },
              { value: "B", label: "Warm" },
              { value: "C", label: "Cold" },
            ]}
          />
        </div>
        <div className="w-[calc(50%-5px)] sm:w-[140px]">
          <label htmlFor="al-from" className="mb-1 block font-label text-[9px] font-bold uppercase tracking-wider text-on-surface-muted">From</label>
          <input id="al-from" type="date" value={fromDay} max={toDay || undefined}
            onChange={(e) => { setPage(1); setFromDay(e.target.value); }}
            className="h-9 w-full rounded-xl border border-surface-mid bg-white px-2 font-body text-sm text-on-surface" />
        </div>
        <div className="w-[calc(50%-5px)] sm:w-[140px]">
          <label htmlFor="al-to" className="mb-1 block font-label text-[9px] font-bold uppercase tracking-wider text-on-surface-muted">To</label>
          <input id="al-to" type="date" value={toDay} min={fromDay || undefined}
            onChange={(e) => { setPage(1); setToDay(e.target.value); }}
            className="h-9 w-full rounded-xl border border-surface-mid bg-white px-2 font-body text-sm text-on-surface" />
        </div>
        <label className="flex h-9 cursor-pointer items-center gap-2 font-label text-xs font-bold text-on-surface">
          <input type="checkbox" checked={byHand} onChange={(e) => { setPage(1); setByHand(e.target.checked); }} className="h-4 w-4 accent-primary" />
          Only ones I gave by hand
        </label>
        <div className="ml-auto flex w-full items-center justify-end gap-2 sm:w-auto">
          <button onClick={load} disabled={loading}
            className="flex h-9 items-center gap-1.5 rounded-full border border-surface-mid bg-white px-3 font-label text-xs font-bold text-on-surface shadow-sm transition-colors hover:border-primary-200 hover:bg-primary-50 hover:text-primary disabled:opacity-50">
            <RefreshCw size={13} className={loading ? "animate-spin" : ""} /> Refresh
          </button>
          {canDownload && (
            <button onClick={handleExport} disabled={exporting}
              className="flex h-9 items-center gap-1.5 rounded-full border border-primary-200 bg-primary-50 px-3.5 font-label text-xs font-bold text-primary shadow-sm transition-colors hover:bg-primary-100 disabled:opacity-50">
              <Download size={13} /> {exporting ? "Preparing…" : "Download the list"}
            </button>
          )}
        </div>
      </div>

      {/* Table */}
      <div className="hidden overflow-hidden rounded-2xl bg-surface shadow-sm ring-1 ring-[#c4c7c7]/15 md:block">
        <table className="w-full text-left">
          <thead>
            <tr className="border-b border-surface-mid bg-surface-low/60">
              {["Lead", "Segment", "Assigned to", "Reason", "When"].map((h) => (
                <th key={h} className="px-4 py-2.5 font-label text-[9px] font-bold uppercase tracking-widest text-on-surface-muted">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {loading ? (
              <tr><td colSpan={5} className="px-4 py-8 text-center text-on-surface-muted font-body text-sm">Loading…</td></tr>
            ) : entries.length === 0 ? (
              <tr><td colSpan={5} className="px-4 py-8 text-center text-on-surface-muted font-body text-sm">No assignments recorded yet.</td></tr>
            ) : entries.map((e) => (
              <tr key={e.id} className="border-b border-surface-mid/50 hover:bg-surface-subtle/40">
                <td className="px-4 py-2.5">
                  <span className="block font-body text-sm font-medium text-on-surface">{leadLabelOr(asLead(e), "—")}</span>
                  <span className="block font-body text-xs text-on-surface-muted">{leadSubLabel(asLead(e))}</span>
                </td>
                <td className="px-4 py-2.5">
                  <span className={`px-2 py-0.5 rounded-lg border font-label text-xs font-semibold ${SEGMENT_STYLE[e.segment || "C"] || SEGMENT_STYLE.C}`}>
                    {SEGMENT_LABEL[e.segment || "C"] || e.segment}
                  </span>
                </td>
                <td className="px-4 py-2.5 font-body text-sm text-on-surface">
                  {e.event_type === "reassigned" && e.prev_caller_name ? (
                    <span className="flex items-center gap-1.5">
                      <span className="text-on-surface-muted line-through">{e.prev_caller_name}</span>
                      <ArrowRight size={12} className="text-amber-500" />
                      <span className="font-medium">{e.caller_name || "—"}</span>
                    </span>
                  ) : (
                    <span className="font-medium">{e.caller_name || "—"}</span>
                  )}
                </td>
                <td className="px-4 py-2.5 font-body text-xs text-on-surface-muted">
                  {assignmentReasonLabel(e.reason, e.prev_caller_name)}
                  <span className="block text-[10px] opacity-70">{e.method}</span>
                </td>
                <td className="px-4 py-2.5 font-body text-xs text-on-surface-muted whitespace-nowrap">{timeAgo(e.created_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* Phone cards */}
      <div className="space-y-2 md:hidden">
        {loading ? (
          <p className="rounded-2xl bg-surface px-4 py-8 text-center font-body text-sm text-on-surface-muted ring-1 ring-[#c4c7c7]/15">Loading…</p>
        ) : entries.length === 0 ? (
          <p className="rounded-2xl bg-surface px-4 py-8 text-center font-body text-sm text-on-surface-muted ring-1 ring-[#c4c7c7]/15">No assignments recorded yet.</p>
        ) : entries.map((e) => (
          <MobileRecordCard key={e.id} className="p-3">
            <MobileRecordHeader
              title={leadLabelOr(asLead(e), "—")}
              subtitle={leadSubLabel(asLead(e)) || undefined}
              aside={
                <span className="flex flex-col items-end gap-1">
                  <span className={`rounded-lg border px-2 py-0.5 font-label text-xs font-semibold ${SEGMENT_STYLE[e.segment || "C"] || SEGMENT_STYLE.C}`}>
                    {SEGMENT_LABEL[e.segment || "C"] || e.segment}
                  </span>
                  <span className="font-body text-xs text-on-surface-muted">{timeAgo(e.created_at)}</span>
                </span>
              }
            />
            <div className="mt-2 font-body text-[13px] text-on-surface">
              {e.event_type === "reassigned" && e.prev_caller_name ? (
                <span className="flex flex-wrap items-center gap-1.5">
                  <span className="text-on-surface-muted line-through">{e.prev_caller_name}</span>
                  <ArrowRight size={12} className="text-amber-500" aria-hidden />
                  <span className="font-medium">{e.caller_name || "—"}</span>
                </span>
              ) : (
                <span className="font-medium">{e.caller_name || "—"}</span>
              )}
            </div>
            <div className="mt-1 font-body text-xs text-on-surface-muted">{assignmentReasonLabel(e.reason, e.prev_caller_name)}</div>
          </MobileRecordCard>
        ))}
      </div>

      {/* Pagination */}
      <Pagination page={page} total={total} onPageChange={setPage} noun="entries" className="mt-4 rounded-2xl border border-border-subtle bg-white shadow-sm" />
    </div>
  );
}
