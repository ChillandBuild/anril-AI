"use client";

import { useState } from "react";
import type { ReactNode } from "react";
import { Loader2 } from "lucide-react";
import { toast } from "sonner";
import { useSyncStart } from "@/hooks/useApi";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";
import { addDays, isoLocal, shortDay } from "./dateRanges";

/** Today minus N months, clamped to the end of the target month (31 Mar - 1 month = 28/29 Feb). */
function monthsBack(months: number) {
  const today = new Date();
  const target = new Date(today.getFullYear(), today.getMonth() - months, 1);
  const lastDay = new Date(target.getFullYear(), target.getMonth() + 1, 0).getDate();
  target.setDate(Math.min(today.getDate(), lastDay));
  return isoLocal(target);
}

type SyncOption = { value: string; label: string; date?: string };

/**
 * History presets. A preset may never reach before the account's first ad:
 * any preset dated on or before it collapses into one "Since your first ad" option
 * dated to that ad, so no two options share a date.
 */
function buildSyncOptions(earliestAd: string): SyncOption[] {
  const presets = [1, 2, 3].map((months) => ({
    date: monthsBack(months),
    label: months === 1 ? "Last 1 month" : `Last ${months} months`,
  }));
  const asOption = (preset: { date: string; label: string }): SyncOption => ({ value: preset.date, label: preset.label, date: preset.date });
  const custom: SyncOption = { value: "custom", label: "Another date" };
  if (!earliestAd || presets.every((preset) => preset.date > earliestAd)) return [...presets.map(asOption), custom];
  return [
    ...presets.filter((preset) => preset.date > earliestAd).map(asOption),
    { value: earliestAd, label: "Since your first ad", date: earliestAd },
    custom,
  ];
}

/** The last line of the dates menu: "Ad data from 6 Oct 2026 · Change". */
export function HistoryRow({ canManage, onChange }: { canManage: boolean; onChange: () => void }) {
  const { data: syncStart } = useSyncStart();
  return (
    <div className="-mx-2 -mb-2 mt-2 flex min-h-11 items-center gap-2 border-t border-[#eef2f6] px-5 font-body text-xs text-[#475569]">
      <span className="min-w-0 flex-1">
        {syncStart?.start_date
          ? <>Ad data from <b className="text-[#0A1528]">{shortDay(syncStart.start_date)}</b></>
          : <>No history date set for this account</>}
      </span>
      {/* Only once the saved date is known: the panel starts from it. */}
      {canManage && syncStart && (
        <button type="button" onClick={onChange} aria-label="Change how far back ad data goes"
          className="shrink-0 py-2 font-label text-xs font-bold text-primary-700 hover:text-primary-900">
          Change
        </button>
      )}
    </div>
  );
}

/**
 * How far back Anril pulls ad data from Meta. One setting per ad account, shared
 * by the Messaging ads and All ads tabs. Saving re-pulls history in the
 * background; `onSaved` reloads the caller's table.
 */
export function HistoryPanel({ note, onSaved, onDone }: { note: ReactNode; onSaved?: () => unknown; onDone: () => void }) {
  const { data: syncStart, mutate: mutateSyncStart } = useSyncStart();
  const today = isoLocal(new Date());
  const historyFloor = syncStart ? addDays(today, -syncStart.max_history_days) : "";
  const earliestAd = (syncStart?.earliest_ad_start ?? "").slice(0, 10);
  // Another date may go no earlier than the later of: the earliest ad's start, or the history limit.
  const customMin = earliestAd && earliestAd > historyFloor ? earliestAd : historyFloor;
  const options = buildSyncOptions(earliestAd);
  const saved = (syncStart?.start_date ?? "").slice(0, 10);
  const [choice, setChoice] = useState(() => options.find((option) => option.date === saved)?.value ?? "custom");
  const [customDate, setCustomDate] = useState(saved || customMin || today);
  const [saving, setSaving] = useState(false);
  const chosen = choice === "custom" ? customDate : choice;

  async function save() {
    if (!chosen) return;
    setSaving(true);
    try {
      await api.inboundLeads.setSyncStart(chosen);
      toast.success(`Pulling ad data from ${shortDay(chosen)} — this can take a few minutes.`);
      onDone();
      await Promise.all([mutateSyncStart(), onSaved?.()]);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not save the history date");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="pb-1">
      <div role="radiogroup" aria-label="How far back to pull ad data">
        {options.map((option) => {
          const tooOld = option.date !== undefined && Boolean(historyFloor) && option.date < historyFloor;
          const selected = choice === option.value;
          return (
            <label key={option.value}
              className={cn(
                "flex min-h-10 cursor-pointer items-center gap-2.5 rounded-xl px-3 font-label text-sm font-bold",
                selected ? "bg-primary-50 text-primary-800" : "text-[#0A1528] hover:bg-stone-50",
                tooOld && "cursor-not-allowed opacity-40",
              )}>
              <input type="radio" name="sync-start-range" value={option.value}
                checked={selected} disabled={tooOld}
                onChange={() => setChoice(option.value)}
                className="h-4 w-4 accent-primary-600" />
              <span className="flex-1">{option.label}</span>
              {option.date && <span className="whitespace-nowrap font-body text-xs font-medium text-[#64748b]">{shortDay(option.date, false)}</span>}
            </label>
          );
        })}
      </div>
      {choice === "custom" && (
        <input type="date" aria-label="Start date" value={customDate}
          min={customMin || undefined} max={today}
          onChange={(event) => setCustomDate(event.target.value)}
          className="mx-1 mt-1 h-10 w-[calc(100%-0.5rem)] rounded-xl border border-[#e2e8f0] bg-white px-3 font-body text-sm font-semibold text-on-surface focus:outline-none focus:ring-2 focus:ring-primary-200" />
      )}
      <p className="mt-2 px-3 font-body text-xs leading-relaxed text-[#64748b]">{note}</p>
      {earliestAd && !options.some((option) => option.date === earliestAd) && (
        <p className="mt-1 px-3 font-body text-xs leading-relaxed text-[#64748b]">
          Your first ad on this account was created on {shortDay(earliestAd)}.
        </p>
      )}
      <button type="button" onClick={save} disabled={saving || !chosen}
        className="mx-1 mt-3 flex h-10 w-[calc(100%-0.5rem)] items-center justify-center gap-2 rounded-xl bg-primary font-label text-sm font-bold text-white transition hover:bg-primary/90 disabled:opacity-40">
        {saving && <Loader2 size={14} className="animate-spin" />}
        {saving ? "Saving…" : "Save"}
      </button>
    </div>
  );
}
