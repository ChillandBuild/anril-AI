"use client";

import { Minus, Plus } from "lucide-react";
import type { LeadReplySettings } from "@/lib/api";
import { SwitchPill } from "@/components/ui/controls";

const CELL = "flex flex-col gap-1.5 border-b border-border-subtle px-[18px] py-3 sm:border-b-0 sm:border-r last:border-0";
const CELL_TITLE = "font-label text-[11px] font-extrabold uppercase tracking-wider text-ink-muted";
const TIME_INPUT = "h-8 rounded-lg border border-border bg-white px-1.5 text-[13px] font-semibold focus:border-primary focus:outline-none disabled:opacity-50";

const sameSettings = (a: LeadReplySettings, b: LeadReplySettings) =>
  a.quiet_enabled === b.quiet_enabled &&
  a.quiet_start === b.quiet_start &&
  a.quiet_end === b.quiet_end &&
  a.daily_cap === b.daily_cap;

/** The four-cell strip above a follow-up list: how it runs, the 24-hour window, the daily limit and quiet hours. */
export default function FollowUpSettingsStrip({
  settings,
  saved,
  saving,
  canManage,
  onChange,
  onSave,
  howItRuns,
  windowText,
  capNote,
  quietTitle,
}: {
  settings: LeadReplySettings | null;
  saved: LeadReplySettings | null;
  saving: boolean;
  canManage: boolean;
  onChange: (patch: Partial<LeadReplySettings>) => void;
  onSave: () => void;
  howItRuns: string;
  windowText: string;
  capNote: string;
  quietTitle: string;
}) {
  const dirty = saved !== null && settings !== null && !sameSettings(saved, settings);

  return (
    <div className="grid grid-cols-[repeat(auto-fit,minmax(min(250px,100%),1fr))] overflow-hidden rounded-2xl border border-border bg-white">
      <div className={CELL}>
        <span className={CELL_TITLE}>How it runs</span>
        <span className="text-[13px] leading-snug text-ink">{howItRuns}</span>
      </div>
      <div className={CELL}>
        <span className={CELL_TITLE}>24-hour window</span>
        <span className="text-[13px] leading-snug text-ink">{windowText}</span>
      </div>
      <div className={CELL}>
        <span className={CELL_TITLE}>Daily limit per lead</span>
        <div className="flex items-center gap-2">
          <div className="inline-flex items-center rounded-lg border border-border bg-white">
            <button
              type="button"
              aria-label="Lower the daily limit"
              disabled={!canManage || !settings || settings.daily_cap <= 1}
              onClick={() => settings && onChange({ daily_cap: settings.daily_cap - 1 })}
              className="flex h-8 w-8 items-center justify-center disabled:opacity-40"
            >
              <Minus size={14} aria-hidden />
            </button>
            <span className="w-7 text-center text-[15px] font-extrabold">{settings?.daily_cap ?? "–"}</span>
            <button
              type="button"
              aria-label="Raise the daily limit"
              disabled={!canManage || !settings || settings.daily_cap >= 10}
              onClick={() => settings && onChange({ daily_cap: settings.daily_cap + 1 })}
              className="flex h-8 w-8 items-center justify-center disabled:opacity-40"
            >
              <Plus size={14} aria-hidden />
            </button>
          </div>
          <span className="text-xs text-ink-secondary">{capNote}</span>
        </div>
      </div>
      <div className={CELL}>
        <div className="flex items-center justify-between gap-2">
          <span className={CELL_TITLE}>{quietTitle}</span>
          <div className="flex items-center gap-2">
            {dirty && canManage && (
              <button
                type="button"
                onClick={onSave}
                disabled={saving}
                className="h-7 rounded-lg bg-primary px-2.5 text-xs font-bold text-white hover:bg-primary-900 disabled:opacity-60"
              >
                Save
              </button>
            )}
            <SwitchPill
              size="sm"
              on={settings?.quiet_enabled ?? false}
              disabled={!canManage || !settings}
              onChange={(next) => onChange({ quiet_enabled: next })}
              aria-label="Quiet hours on or off"
            />
          </div>
        </div>
        {settings?.quiet_enabled ? (
          <div className="flex items-center gap-1.5">
            <input
              type="time"
              aria-label="Quiet hours start"
              value={settings.quiet_start}
              disabled={!canManage}
              onChange={(e) => onChange({ quiet_start: e.target.value })}
              className={TIME_INPUT}
            />
            <span aria-hidden className="text-ink-muted">→</span>
            <input
              type="time"
              aria-label="Quiet hours end"
              value={settings.quiet_end}
              disabled={!canManage}
              onChange={(e) => onChange({ quiet_end: e.target.value })}
              className={TIME_INPUT}
            />
          </div>
        ) : (
          <span className="text-[13px] leading-snug text-ink">Off. Messages can go at any time, day or night.</span>
        )}
      </div>
    </div>
  );
}
