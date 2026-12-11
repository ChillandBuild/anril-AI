"use client";
import { Select } from "@/components/ui/Select";

/** Select value for "Off" (the API stores null). */
export const REMINDER_OFF = "off";
export const DEFAULT_REMINDER_HOUR = 10;

function hour12(h: number): string {
  return `${h % 12 === 0 ? 12 : h % 12} ${h < 12 ? "AM" : "PM"}`;
}

/** Off, then 6 AM … 11 PM (India time), as the backend accepts (6..23). */
export function reminderHourOptions() {
  return [
    { value: REMINDER_OFF, label: "Off" },
    ...Array.from({ length: 18 }, (_, i) => ({ value: String(i + 6), label: hour12(i + 6) })),
  ];
}

/** `undefined` (never saved, or an older server) is the default 10 AM; `null` is Off. */
export function reminderSelectValue(value: number | null | undefined): string {
  return value === null ? REMINDER_OFF : String(value ?? DEFAULT_REMINDER_HOUR);
}

/**
 * Settings › Notifications: the hour of the daily "chats still waiting for a person" reminder.
 */
export function ReminderHourRow({
  value,
  onChange,
  disabled,
  alertOff,
}: {
  value: number | null | undefined;
  onChange: (hour: number | null) => void;
  disabled?: boolean;
  /** The "Nobody replied" alert is switched off, which also silences this reminder. */
  alertOff?: boolean;
}) {
  return (
    <div className="rounded-2xl border border-border-subtle bg-surface-subtle p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <p className="font-body text-sm font-semibold text-ink">Daily reminder · chats waiting for a person</p>
          <p className="mt-0.5 font-body text-xs text-ink-muted">
            One message a day while chats still wait for your team. Comes through in quiet hours.
          </p>
          {alertOff && (
            <p className="mt-1 font-body text-xs text-ink-muted">Off while the “Nobody replied” alert is off.</p>
          )}
        </div>
        <Select
          value={reminderSelectValue(value)}
          disabled={disabled}
          onChange={(v) => onChange(v === REMINDER_OFF ? null : parseInt(v))}
          aria-label="Daily reminder time"
          className="w-auto min-w-[110px]"
          options={reminderHourOptions()}
        />
      </div>
    </div>
  );
}
