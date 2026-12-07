"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { toast } from "sonner";
import { api, type LeadReplyHistoryPage } from "@/lib/api";
import { SegmentBadge } from "@/components/segment-badge";
import { Pagination } from "@/components/ui/Pagination";
import { HISTORY_PER_PAGE, HISTORY_STATUS, formatSentIst } from "./leadReplyLogic";

const COLS = "grid grid-cols-[40px_1.2fr_1.1fr_64px_110px_1fr_1.2fr_1.1fr_88px_1.4fr_112px] items-center gap-2.5 px-3";

/** One line per send, 25 to a page, newest first. */
export default function LeadReplyHistory({ followUpId }: { followUpId: string }) {
  const [page, setPage] = useState(1);
  const [result, setResult] = useState<LeadReplyHistoryPage | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let live = true;
    setLoading(true);
    api.leadReplyFollowUps
      .history(followUpId, page)
      .then((r) => live && setResult(r))
      .catch((err) => live && toast.error(err instanceof Error ? err.message : "Could not load the history"))
      .finally(() => live && setLoading(false));
    return () => {
      live = false;
    };
  }, [followUpId, page]);

  const rows = result?.data ?? [];
  const first = (page - 1) * HISTORY_PER_PAGE;

  return (
    <div className="space-y-2 rounded-b-2xl border-t border-border-subtle bg-surface-mid/40 px-4 pb-3 pt-2.5">
      <span className="text-[13px] font-bold text-ink-secondary">Sent by this follow-up · newest first</span>
      <div className="overflow-x-auto rounded-[10px] border border-border bg-white">
        <div className="min-w-[1180px]">
          <div className={`${COLS} border-b border-border-subtle bg-surface-mid/60 py-2 font-label text-[11px] font-extrabold uppercase tracking-wider text-ink-muted`}>
            <span>#</span><span>Lead</span><span>Phone</span><span>Step</span><span>Type</span><span>Source</span><span>What went</span><span>Sent</span><span>Status</span><span>Why</span><span />
          </div>
          {loading && !result ? (
            <p className="px-3 py-4 text-xs text-ink-muted">Loading…</p>
          ) : rows.length === 0 ? (
            <p className="px-3 py-4 text-xs text-ink-muted">Nothing sent yet.</p>
          ) : (
            rows.map((r, i) => {
              const st = HISTORY_STATUS[r.status] ?? { label: r.status, cls: "text-ink" };
              const seg = r.lead_segment;
              return (
                <div key={r.id} className={`${COLS} h-10 whitespace-nowrap border-b border-border-subtle text-[13px] last:border-b-0`}>
                  <span className="text-ink-muted">{first + i + 1}</span>
                  <span className="truncate font-bold">{r.lead_name || "—"}</span>
                  <span className="text-ink-secondary">{r.lead_phone || "—"}</span>
                  <span className="font-bold text-primary-900">Step {r.step_number}</span>
                  <span>{seg === "A" || seg === "B" || seg === "C" || seg === "D" ? <SegmentBadge segment={seg} /> : "—"}</span>
                  <span className="truncate text-ink-secondary">{r.source_label || "—"}</span>
                  <span className="truncate text-ink-secondary">{r.what || "—"}</span>
                  <span className="text-ink-secondary">{formatSentIst(r.sent_at)}</span>
                  <span title={r.reason ?? undefined} className={`font-bold ${st.cls}`}>{st.label}</span>
                  {r.why ? (
                    <span
                      title={r.why}
                      className={`truncate ${r.status === "not_sent" || r.status === "waiting" ? "text-orange-800" : "text-ink-secondary"}`}
                    >
                      {r.why}
                    </span>
                  ) : (
                    <span className="text-ink-muted">—</span>
                  )}
                  <Link
                    href={`/dashboard/conversations?lead=${encodeURIComponent(r.lead_id)}`}
                    className="inline-flex h-7 items-center justify-self-end rounded-lg border border-primary-100 bg-primary-50 px-2.5 text-xs font-bold text-primary-900 hover:bg-primary-100"
                  >
                    Open chat →
                  </Link>
                </div>
              );
            })
          )}
        </div>
      </div>
      <Pagination page={page} total={result?.total ?? 0} onPageChange={setPage} pageSize={HISTORY_PER_PAGE} noun="sends" className="border-t-0 px-0" />
    </div>
  );
}
