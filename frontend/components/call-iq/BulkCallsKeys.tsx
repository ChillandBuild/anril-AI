"use client";
import { Plus, X } from "lucide-react";
import { Select } from "@/components/ui/Select";
import { cn } from "@/lib/utils";
import { MAX_KEY_ROWS, OTHER_KEYS, nextCallingStartText, scheduleBounds, type KeyRow, type VoiceKeyAction } from "@/lib/voiceCampaigns";

const addBtn = "inline-flex items-center gap-1.5 font-label text-sm font-semibold text-primary hover:underline disabled:cursor-not-allowed disabled:opacity-50";

/** "Other keys (optional)": up to 3 rows of a key and what a press of it does. */
/** The small teal tag on a setting that came from an old campaign ("Copy settings"). */
export function CopiedTag() {
  return <span className="shrink-0 rounded-full bg-primary-50 px-2 py-0.5 font-label text-[11px] font-bold text-primary-700">Copied</span>;
}

export function OtherKeys(p: {
  copied?: boolean;
  rows: KeyRow[];
  onChange: (rows: KeyRow[]) => void;
  /** Whether "Ring a free telecaller" can be offered (a telecaller has a mobile number). */
  canConnect: boolean;
  disabled: boolean;
}) {
  const actions: { value: VoiceKeyAction; label: string }[] = [
    ...(p.canConnect ? [{ value: "connect" as const, label: "Ring a free telecaller" }] : []),
    { value: "callback", label: "Put them in the call-back list" },
    { value: "stop", label: "Stop calling this number" },
  ];
  const patch = (i: number, change: Partial<KeyRow>) =>
    p.onChange(p.rows.map((r, at) => (at === i ? { ...r, ...change } : r)));

  return (
    <fieldset className="mt-5" disabled={p.disabled}>
      <legend className="flex items-center gap-2 font-label text-sm font-semibold text-on-surface">Other keys (optional){p.copied && <CopiedTag />}</legend>
      {p.rows.length > 0 && (
        <div className="mt-2 space-y-2">
          {p.rows.map((r, i) => {
            const taken = new Set(p.rows.filter((_, at) => at !== i).map((x) => x.key));
            return (
              <div key={i} className="flex items-center gap-2">
                <div className="w-24 shrink-0">
                  <Select
                    aria-label={`Key for row ${i + 1}`}
                    value={r.key}
                    onChange={(v) => patch(i, { key: v })}
                    placeholder="Key"
                    disabled={p.disabled}
                    options={OTHER_KEYS.map((k) => ({ value: k, label: `Press ${k}`, text: k, disabled: taken.has(k) }))}
                  />
                </div>
                <div className="min-w-0 flex-1">
                  <Select
                    aria-label={`Action for row ${i + 1}`}
                    value={r.action}
                    onChange={(v) => patch(i, { action: v as VoiceKeyAction })}
                    placeholder="Pick an action"
                    disabled={p.disabled}
                    options={actions}
                  />
                </div>
                <button
                  type="button"
                  onClick={() => p.onChange(p.rows.filter((_, at) => at !== i))}
                  disabled={p.disabled}
                  aria-label={`Remove row ${i + 1}`}
                  className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg text-gray-500 hover:bg-surface-low hover:text-on-surface disabled:opacity-50"
                >
                  <X size={15} />
                </button>
              </div>
            );
          })}
        </div>
      )}
      {p.rows.length < MAX_KEY_ROWS && (
        <button
          type="button"
          onClick={() => p.onChange([...p.rows, { key: OTHER_KEYS.find((k) => !p.rows.some((r) => r.key === k)) ?? "", action: "" }])}
          disabled={p.disabled}
          className={cn(addBtn, p.rows.length > 0 ? "mt-2" : "mt-1")}
        >
          <Plus size={14} /> Add a key
        </button>
      )}
      <p className="mt-2 font-body text-xs text-gray-500">Say these keys in your recording.</p>
    </fieldset>
  );
}

/** "When to start": now, or a day and time later. */
export function WhenToStart(p: {
  when: "now" | "later";
  onWhen: (w: "now" | "later") => void;
  at: string;
  onAt: (v: string) => void;
  callingHours: string;
  disabled: boolean;
}) {
  const bounds = scheduleBounds();
  const startsAt = nextCallingStartText();
  const options: { value: "now" | "later"; label: string; help: string }[] = [
    { value: "now", label: "Start now", help: startsAt ? `Outside calling hours: the first call rings at ${startsAt}.` : `Calls go out during calling hours (${p.callingHours}).` },
    { value: "later", label: "Schedule for later", help: "Pick a day and time." },
  ];
  return (
    <fieldset className="mt-5" disabled={p.disabled}>
      <legend className="font-label text-sm font-semibold text-on-surface">When to start</legend>
      <div className="mt-2 space-y-2">
        {options.map((o) => {
          const checked = p.when === o.value;
          return (
            <label
              key={o.value}
              className={cn(
                "flex items-start gap-3 rounded-xl border px-4 py-3 transition-colors",
                checked ? "border-primary bg-primary-50" : "border-gray-200",
                p.disabled ? "cursor-not-allowed opacity-60" : "cursor-pointer hover:bg-surface-low",
              )}
            >
              <input
                type="radio"
                name="bulk-calls-when"
                value={o.value}
                checked={checked}
                onChange={() => p.onWhen(o.value)}
                className="mt-1 h-4 w-4 shrink-0 accent-primary"
              />
              <span className="min-w-0">
                <span className="block font-label text-sm font-semibold text-on-surface">{o.label}</span>
                <span className="block font-body text-xs text-gray-500">{o.help}</span>
              </span>
            </label>
          );
        })}
      </div>
      {p.when === "later" && (
        <div className="mt-3">
          <input
            type="datetime-local"
            value={p.at}
            min={bounds.min}
            max={bounds.max}
            onChange={(e) => p.onAt(e.target.value)}
            aria-label="Day and time to start, India time"
            className="rounded-xl border-0 bg-surface-low px-4 py-2.5 font-body text-sm text-on-surface outline-none focus:ring-2 focus:ring-primary"
          />
          <p className="mt-1.5 font-body text-xs text-gray-500">India time (IST). Calls can start between 9 am and 9 pm.</p>
        </div>
      )}
    </fieldset>
  );
}
