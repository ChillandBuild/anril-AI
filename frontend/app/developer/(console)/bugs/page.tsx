"use client";
import { useEffect, useState } from "react";
import useSWR from "swr";
import { CheckCircle2, ExternalLink, RefreshCw } from "lucide-react";
import { Pagination } from "@/components/ui/Pagination";
import { SegmentedControl } from "@/components/ui/SegmentedControl";
import { developerFetch } from "@/lib/developer";
import { relTime } from "@/lib/operator";
import { clampPage, PAGE_SIZE } from "@/lib/pagination";
import { SOURCES, STATUSES, bugActions, bugText, type Bug, type BugList, type BugStatus, type BugView } from "./bugs";

const EMPTY: Record<BugView, string> = {
  open: "No open bugs",
  fixed: "Nothing marked fixed yet",
  dismissed: "Nothing dismissed",
};

export default function BugsPage() {
  const [view, setView] = useState<BugView>("open");
  const [page, setPage] = useState(1);
  const [saving, setSaving] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const { data, error, isLoading, isValidating, mutate } = useSWR<BugList, Error>(
    ["developer:bugs", view, page],
    () => developerFetch<BugList>(`/bugs?view=${view}&page=${page}`),
    { refreshInterval: 60_000 },
  );
  const total = data?.counts[view] ?? 0;

  // The last bug on the last page was moved away: go back to a page that exists.
  useEffect(() => {
    if (data) setPage((p) => clampPage(p, total));
  }, [data, total]);

  async function move(bug: Bug, to: BugStatus) {
    if (saving) return;
    setSaving(bug.id);
    setSaveError(null);
    try {
      await developerFetch(`/bugs/${bug.id}`, { method: "PATCH", body: { status: to } });
      await mutate();
    } catch (e) {
      setSaveError(`"${bug.title}" was not changed: ${e instanceof Error ? e.message : "something went wrong"}`);
    } finally {
      setSaving(null);
    }
  }

  const tab = (value: BugView, label: string) => ({ value, label: data ? `${label} (${data.counts[value].toLocaleString("en-IN")})` : label });

  return (
    <div className="mx-auto max-w-5xl px-5 py-8 lg:px-8">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-bold text-ink">Bugs and fixes</h1>
        <button type="button" onClick={() => mutate()} className="flex items-center gap-1.5 text-sm text-ink-muted hover:text-ink">
          <RefreshCw size={14} className={isValidating ? "animate-spin" : ""} aria-hidden /> Refresh
        </button>
      </div>
      <p className="mt-1 text-sm text-ink-muted">What admins report, and background jobs that fail. The same error is one line with a count.</p>

      <SegmentedControl
        aria-label="Which bugs"
        className="mt-5"
        value={view}
        onChange={(v) => { setView(v); setPage(1); setSaveError(null); }}
        options={[tab("open", "Open"), tab("fixed", "Fixed"), tab("dismissed", "Dismissed")]}
      />

      {error && <p role="alert" className="mt-4 rounded-lg bg-rose-50 p-3 text-sm text-rose-700">Could not load the bugs: {error.message}</p>}
      {saveError && <p role="alert" className="mt-4 rounded-lg bg-rose-50 p-3 text-sm text-rose-700">{saveError}</p>}

      {isLoading && (
        <div aria-label="Loading" className="mt-4 animate-pulse divide-y divide-border-subtle rounded-card border border-border bg-white">
          {[0, 1, 2].map((i) => (
            <div key={i} className="px-5 py-4">
              <div className="h-4 w-64 max-w-full rounded bg-surface-mid" />
              <div className="mt-2 h-3 w-40 rounded bg-surface-mid" />
            </div>
          ))}
        </div>
      )}

      {data && total === 0 && (
        <div className="mt-4 flex flex-col items-center rounded-card border border-border bg-white px-6 py-14 text-center">
          <CheckCircle2 size={24} className="text-emerald-600" aria-hidden />
          <p className="mt-3 text-sm font-semibold text-ink">{EMPTY[view]}</p>
        </div>
      )}

      {data && data.items.length > 0 && (
        <ul className="mt-4 divide-y divide-border-subtle rounded-card border border-border bg-white shadow-sm">
          {data.items.map((bug) => <BugRow key={bug.id} bug={bug} busy={saving !== null} onMove={(to) => move(bug, to)} />)}
        </ul>
      )}
      {total > PAGE_SIZE && <Pagination page={page} total={total} onPageChange={setPage} noun="bugs" className="mt-4" />}

      <p className="mt-4 text-xs leading-relaxed text-ink-muted">
        A fixed error that comes back starts a new line. A dismissed one stays hidden and only its count goes up.
      </p>
    </div>
  );
}

function BugRow({ bug, busy, onMove }: { bug: Bug; busy: boolean; onMove: (to: BugStatus) => void }) {
  const status = STATUSES[bug.status];
  const text = bugText(bug);
  const { section, reported_by, message_id } = bug.detail;
  const facts = [
    SOURCES[bug.source],
    bug.business ?? (bug.source === "health_check" ? "All clients" : "No client"),
    section && `${section} page`,
    reported_by && `from ${reported_by}`,
    message_id && `message ${message_id}`,
    bug.severity !== "warning" && (bug.severity === "info" ? "low priority" : "critical"),
  ].filter(Boolean);
  return (
    <li className="px-5 py-4">
      <div className="flex flex-wrap items-start gap-x-4 gap-y-2">
        <div className="min-w-0 flex-1 basis-60">
          <p className="break-words text-sm font-semibold text-ink">{bug.title}</p>
          {text && <p className="mt-0.5 whitespace-pre-line break-words text-sm text-ink-secondary">{text}</p>}
          <p className="mt-1 break-words text-xs text-ink-muted">{facts.join(" · ")}</p>
        </div>
        <div className="flex shrink-0 basis-full items-center gap-3 text-xs text-ink-muted sm:block sm:basis-auto sm:text-right">
          <span className={`inline-block rounded-full px-2 py-0.5 text-[11px] font-semibold ${status.badge}`}>{status.label}</span>
          <p className="sm:mt-1.5" title={new Date(bug.last_seen_at).toLocaleString("en-IN")}>
            {bug.occurrences > 1 && `${bug.occurrences.toLocaleString("en-IN")} times, last `}{relTime(bug.last_seen_at)}
          </p>
        </div>
      </div>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        {bugActions(bug.status).map((a) => (
          <button
            key={a.to}
            type="button"
            disabled={busy}
            onClick={() => onMove(a.to)}
            className="rounded-lg border border-border px-3 py-1.5 text-xs font-semibold text-ink-secondary hover:bg-surface-mid hover:text-ink disabled:opacity-60"
          >
            {a.label}
          </button>
        ))}
        {bug.pr_url && (
          <a href={bug.pr_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-xs font-semibold text-primary hover:underline">
            See the fix <ExternalLink size={12} aria-hidden />
          </a>
        )}
      </div>
    </li>
  );
}
