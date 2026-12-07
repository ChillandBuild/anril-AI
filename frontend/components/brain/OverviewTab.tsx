"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { toast } from "sonner";
import { AlertCircle, Ban, History, Loader2, Target, UserRound } from "lucide-react";
import { apiFetch } from "@/lib/api";
import type { ReportCard } from "@/lib/aiSetupApi";
import { cn } from "@/lib/utils";
import { toggleGoal } from "./BrainOverview";
import { changeLabel, missingLinks, overviewTiles } from "./overviewTiles";
import type { BrainOverviewData } from "./types";

const DESCRIPTION_HREF = "/dashboard/knowledge?tab=description";
const card = "rounded-2xl border border-border bg-white p-4 shadow-card";

export interface OverviewTabProps {
  overview: BrainOverviewData | null;
  report: ReportCard | null;
  reportPending: boolean;
  error: string | null;
  retry: () => void;
  setOverview: (updater: (prev: BrainOverviewData | null) => BrainOverviewData | null) => void;
  canManage: boolean;
  canSeeMoney: boolean;
}

function when(iso: string | null): string {
  if (!iso) return "";
  return new Date(iso).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit", timeZone: "Asia/Kolkata" });
}

function Ring({ pct }: { pct: number }) {
  const r = 22;
  const c = 2 * Math.PI * r;
  return (
    <svg width="56" height="56" viewBox="0 0 56 56" aria-hidden="true" className="shrink-0">
      <circle cx="28" cy="28" r={r} fill="none" stroke="currentColor" strokeWidth="6" className="text-primary/15" />
      <circle cx="28" cy="28" r={r} fill="none" stroke="currentColor" strokeWidth="6" strokeLinecap="round"
        strokeDasharray={c} strokeDashoffset={c * (1 - pct / 100)} transform="rotate(-90 28 28)" className="text-primary" />
      <text x="28" y="32" textAnchor="middle" className="fill-ink font-display text-[12px] font-bold">{pct}%</text>
    </svg>
  );
}

function LastSevenDays({ report, reportPending, canSeeMoney }: Pick<OverviewTabProps, "report" | "reportPending" | "canSeeMoney">) {
  if (!report) {
    if (!reportPending) return null;
    return <div className="h-20 animate-pulse rounded-2xl border border-border bg-gray-100" aria-hidden="true" data-testid="tiles-skeleton" />;
  }
  const tiles = overviewTiles(report, canSeeMoney);
  return (
    <section aria-label="Last 7 days">
      <div className="mb-2 flex items-center justify-between gap-2">
        <h3 className="font-display text-[15px] font-bold text-ink">Last 7 days</h3>
        <Link href="/dashboard/brain/report-card" className="text-xs font-bold text-primary hover:underline">Full report card ›</Link>
      </div>
      <div className={cn("grid gap-2 grid-cols-2", tiles.length === 4 ? "sm:grid-cols-4" : "sm:grid-cols-3")}>
        {tiles.map((t) => (
          <div key={t.key} className="min-w-0 rounded-2xl border border-border bg-white px-4 py-3 shadow-card">
            <p className="font-display text-2xl font-bold text-ink">{t.value}</p>
            <p className="text-xs text-ink-muted">{t.label}</p>
          </div>
        ))}
      </div>
    </section>
  );
}

function Readiness({ data, canManage }: { data: BrainOverviewData; canManage: boolean }) {
  const links = missingLinks(data);
  return (
    <div className={cn(card, "flex flex-wrap items-center gap-4 border-primary/20 bg-primary-light/40")}>
      <Ring pct={data.knows_pct} />
      <div className="min-w-0 flex-1">
        <p className="font-display text-[15px] font-bold text-ink">Anril knows {data.knows_pct}% of what it needs</p>
        <p className="text-[13px] text-ink-secondary">
          {links.length ? (
            <>Add these to reach 100%:{" "}
              {links.map((l, i) => (
                <span key={l.label}>
                  {i > 0 && " · "}
                  <Link href={l.href} className="font-semibold text-primary hover:underline">{l.label}</Link>
                </span>
              ))}
            </>
          ) : "It has everything on the list. Keep it up to date."}
        </p>
      </div>
      {links.length > 0 && canManage && (
        <Link href={links[0].href} className="inline-flex h-10 items-center rounded-xl bg-primary px-4 text-sm font-bold text-white hover:bg-primary-dark">Fix now</Link>
      )}
    </div>
  );
}

function WhoAnrilIs({ data, canManage }: { data: BrainOverviewData; canManage: boolean }) {
  return (
    <div className={card}>
      <div className="flex items-center justify-between gap-2">
        <h3 className="flex items-center gap-2 font-display text-[15px] font-bold text-ink"><UserRound size={15} className="text-primary" /> Who Anril is</h3>
        {canManage && <Link href={DESCRIPTION_HREF} className="inline-flex min-h-8 items-center px-2 text-xs font-bold text-primary hover:underline">Edit ›</Link>}
      </div>
      <div className="mt-3 grid gap-2 sm:grid-cols-3">
        {[["About", data.who.about], ["Talks like", data.who.talks_like], ["Language", data.who.language]].map(([label, value]) => (
          <div key={label as string} className="min-w-0 rounded-xl border border-border px-3 py-2">
            <p className="text-[11px] text-ink-muted">{label}</p>
            <p className="truncate text-[13px] font-semibold text-ink" title={(value as string) || ""}>{value || <span className="font-normal text-ink-muted">Not written yet</span>}</p>
          </div>
        ))}
      </div>
      <div className="mt-3 flex items-start gap-3 border-t border-border pt-3">
        <Ban size={15} className="mt-0.5 shrink-0 text-red-500" />
        <div className="min-w-0 flex-1">
          <p className="font-display text-[15px] font-bold text-ink">Never do <span className="font-body text-xs font-normal text-ink-muted">· {data.never.count} {data.never.count === 1 ? "rule" : "rules"}</span></p>
          <p className="truncate text-[13px] text-ink-secondary">{data.never.first.length ? data.never.first.slice(0, 2).join(" · ") : "Nothing written yet. Add what Anril must never say or promise."}</p>
        </div>
        {canManage && <Link href={DESCRIPTION_HREF} className="inline-flex min-h-8 shrink-0 items-center px-2 text-xs font-bold text-primary hover:underline">Edit ›</Link>}
      </div>
    </div>
  );
}

function GoalCard({ data, setOverview, canManage }: { data: BrainOverviewData; setOverview: OverviewTabProps["setOverview"]; canManage: boolean }) {
  const [goals, setGoals] = useState<string[]>(data.goals);
  const [saving, setSaving] = useState(false);
  const savedGoalsKey = data.goals.join(",");
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { setGoals(data.goals); }, [savedGoalsKey]);
  const changed = goals.join(",") !== data.goals.join(",");

  async function saveGoals() {
    setSaving(true);
    try {
      const res = await apiFetch<{ goals: string[] }>("/api/v1/brain/goals", { method: "PUT", body: JSON.stringify({ goals }) });
      setOverview((d) => (d ? { ...d, goals: res.goals } : d));
      toast.success("Saved. Anril works towards it from the next message.");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Couldn't save the goals");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className={card}>
      <h3 className="flex flex-wrap items-baseline gap-2 font-display text-[15px] font-bold text-ink">
        <Target size={15} className="self-center text-primary" /> Goal of every chat
        <span className="font-body text-xs font-normal text-ink-muted">pick 1 or 2 · the AI works on one at a time: 1 first, 2 only if the customer says not now</span>
      </h3>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        {data.goal_choices.map((g) => {
          const at = goals.indexOf(g.key);
          return (
            <button key={g.key} type="button" disabled={!canManage} aria-pressed={at >= 0}
              onClick={() => setGoals((cur) => toggleGoal(cur, g.key))}
              className={cn("inline-flex items-center gap-2 rounded-xl border px-3 py-2 text-[13px] font-semibold transition disabled:cursor-not-allowed",
                at >= 0 ? "border-primary bg-primary/5 text-primary" : "border-border text-ink hover:border-ink-muted")}>
              {at >= 0 && <span className="flex h-5 w-5 items-center justify-center rounded-full bg-primary text-[11px] text-white">{at + 1}</span>}
              {g.label}
            </button>
          );
        })}
        {canManage && changed && (
          <button type="button" onClick={() => void saveGoals()} disabled={saving}
            className="ml-auto inline-flex h-9 items-center gap-1.5 rounded-xl bg-primary px-4 text-[13px] font-bold text-white disabled:opacity-50">
            {saving && <Loader2 size={13} className="animate-spin" />} Save
          </button>
        )}
      </div>
      {goals.length === 0 && <p className="mt-2 text-xs text-ink-muted">No goal picked: Anril answers questions and hands over when needed.</p>}
    </div>
  );
}

function RecentChanges({ data }: { data: BrainOverviewData }) {
  return (
    <div className={card}>
      <h3 className="flex items-center gap-2 font-display text-[15px] font-bold text-ink"><History size={15} className="text-primary" /> Recent changes</h3>
      {data.recent.length === 0 ? (
        <p className="mt-2 text-[13px] text-ink-muted">No changes yet.</p>
      ) : (
        <ul className="mt-2 divide-y divide-border">
          {data.recent.map((r) => (
            <li key={r.id} className="py-2">
              <p className="truncate text-[13px] font-semibold text-ink">{changeLabel(r.reason)}</p>
              <p className="text-xs text-ink-muted">{when(r.at)}</p>
            </li>
          ))}
        </ul>
      )}
      <Link href={DESCRIPTION_HREF} className="text-xs font-bold text-primary hover:underline">All versions and undo ›</Link>
    </div>
  );
}

/** The Overview tab: last 7 days, readiness, who Anril is, the goal of every chat, recent changes. */
export function OverviewTab({ overview, report, reportPending, error, retry, setOverview, canManage, canSeeMoney }: OverviewTabProps) {
  if (!overview) {
    if (!error) return null;
    return (
      <div role="alert" className={cn(card, "flex flex-wrap items-center gap-3 border-red-200 bg-red-50")}>
        <AlertCircle size={16} className="shrink-0 text-red-600" />
        <p className="min-w-0 flex-1 text-[13px] text-ink">{error}</p>
        <button type="button" onClick={retry} className="inline-flex h-9 items-center rounded-xl bg-primary px-4 text-[13px] font-bold text-white hover:bg-primary-dark">Try again</button>
      </div>
    );
  }
  return (
    <div className="min-w-0 space-y-3">
      <LastSevenDays report={report} reportPending={reportPending} canSeeMoney={canSeeMoney} />
      <Readiness data={overview} canManage={canManage} />
      <WhoAnrilIs data={overview} canManage={canManage} />
      <GoalCard data={overview} setOverview={setOverview} canManage={canManage} />
      <RecentChanges data={overview} />
    </div>
  );
}
