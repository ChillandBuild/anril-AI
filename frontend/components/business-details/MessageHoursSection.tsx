"use client";

import { SwitchPill } from "@/components/ui/controls";
import { DAY_LABELS, validateMessageHours, type MessageHours } from "@/lib/messageHours";

const TIME_INPUT =
  "w-full rounded-xl border border-border bg-white px-3 py-2.5 font-body text-sm text-ink outline-none transition focus:border-primary focus:ring-2 focus:ring-primary/15 disabled:cursor-not-allowed disabled:opacity-60";
const LABEL = "mb-1.5 block font-label text-xs font-bold uppercase tracking-wider text-ink-secondary";

/** "Messages go out": applies when the page's Save is pressed, never on its own. */
export function MessageHoursSection({
  value,
  onChange,
  canManage,
}: {
  value: MessageHours;
  onChange: (next: MessageHours) => void;
  canManage: boolean;
}) {
  const error = validateMessageHours(value);
  const anyTime = !value.on;
  const toggleDay = (d: number) =>
    onChange({ ...value, days: value.days.includes(d) ? value.days.filter((x) => x !== d) : [...value.days, d].sort() });

  return (
    <section className="rounded-2xl border border-border/70 bg-white p-5 shadow-[0_1px_2px_rgba(28,25,23,0.03)]">
      <div className="mb-4">
        <h2 className="font-display text-base font-bold text-ink">Messages go out</h2>
        <p className="font-body text-xs text-ink-secondary">
          Automatic follow-ups, reminders and offers wait for these hours. Replies, OTPs and messages you schedule go at once.
        </p>
      </div>

      <div className="space-y-4">
        <div className="flex items-start justify-between gap-4 rounded-xl border border-border bg-surface-low p-4">
          <div>
            <p className="font-label text-sm font-semibold text-ink">Send any time (no quiet hours)</p>
            <p className="mt-1 max-w-md font-body text-xs leading-relaxed text-ink-secondary">
              {anyTime
                ? "On: automatic messages can go at any hour, including nights."
                : "Off: automatic messages only go in the days and hours below (India time)."}
            </p>
          </div>
          <SwitchPill
            on={anyTime}
            disabled={!canManage}
            onChange={(next) => onChange({ ...value, on: !next })}
            aria-label="Send any time (no quiet hours)"
          />
        </div>

        {!anyTime && (
          <div className="space-y-4 rounded-xl border border-border p-4">
            <div>
              <span className={LABEL}>Days</span>
              <div className="flex flex-wrap gap-1.5" role="group" aria-label="Days messages go out">
                {DAY_LABELS.map((label, d) => {
                  const picked = value.days.includes(d);
                  return (
                    <button
                      key={label}
                      type="button"
                      aria-pressed={picked}
                      disabled={!canManage}
                      onClick={() => toggleDay(d)}
                      className={`h-9 min-w-[3rem] rounded-xl border px-3 font-label text-sm font-semibold transition disabled:cursor-not-allowed disabled:opacity-60 ${
                        picked
                          ? "border-primary bg-primary/10 text-primary"
                          : "border-border bg-white text-ink-secondary hover:bg-surface-low"
                      }`}
                    >
                      {label}
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <label className="block">
                <span className={LABEL}>From</span>
                <input
                  type="time"
                  className={TIME_INPUT}
                  value={value.start}
                  disabled={!canManage}
                  onChange={(e) => onChange({ ...value, start: e.target.value })}
                />
              </label>
              <label className="block">
                <span className={LABEL}>Until</span>
                <input
                  type="time"
                  className={TIME_INPUT}
                  value={value.end}
                  disabled={!canManage}
                  onChange={(e) => onChange({ ...value, end: e.target.value })}
                />
              </label>
            </div>
            <p className="font-body text-xs text-ink-secondary">
              India time. An end before the start runs past midnight (20:00 to 02:00 is the evening into the night).
            </p>
            {error && (
              <p role="alert" data-field-error className="font-body text-xs font-semibold text-danger">
                {error}
              </p>
            )}
          </div>
        )}
      </div>
    </section>
  );
}
