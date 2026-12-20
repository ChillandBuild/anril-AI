"use client";
import { Plus, Trash2 } from "lucide-react";
import { Select, type SelectOption } from "@/components/ui/Select";
import { BTN_SECONDARY, INPUT_CLS } from "@/app/dashboard/bookings/bookingsUi";
import type { WabaTemplate } from "@/lib/api";
import type { WaitUnit } from "../leads/leadReplyLogic";
import { MAX_STEPS, MAX_TEXT, STAR_REQUEST_TEMPLATE, newStep, type DraftStep } from "./journeysLogic";

const UNITS: SelectOption[] = [
  { value: "minutes", label: "minutes" },
  { value: "hours", label: "hours" },
  { value: "days", label: "days" },
];
const KINDS: SelectOption[] = [
  { value: "text", label: "Your text" },
  { value: "template", label: "A template" },
];

function templateOptions(list: WabaTemplate[], keep: string): SelectOption[] {
  const opts: SelectOption[] = list.map((t) => ({ value: t.name, label: t.name }));
  // A saved choice that is no longer in the list stays visible, so saving doesn't silently drop it.
  if (keep && !opts.some((o) => o.value === keep)) opts.unshift({ value: keep, label: `${keep} (not approved now)` });
  return opts;
}

/** Each step: "Wait [n] [unit], then send" your text (with a backup template) or a template. */
export function JourneySteps({
  steps,
  onChange,
  approved,
  allTemplates,
  disabled,
  problemStep,
}: {
  steps: DraftStep[];
  onChange: (steps: DraftStep[]) => void;
  approved: WabaTemplate[];
  allTemplates: WabaTemplate[];
  disabled: boolean;
  problemStep: number | null;
}) {
  const set = (i: number, patch: Partial<DraftStep>) => onChange(steps.map((s, k) => (k === i ? { ...s, ...patch } : s)));
  const bodyOf = (name: string) => approved.find((t) => t.name === name)?.body_text ?? "";
  const skipOptions = (keep: string) => {
    const names = new Set(allTemplates.map((t) => t.name));
    const opts: SelectOption[] = [];
    if (!names.has(STAR_REQUEST_TEMPLATE)) opts.push({ value: STAR_REQUEST_TEMPLATE, label: `${STAR_REQUEST_TEMPLATE} (star request)` });
    allTemplates.forEach((t) => opts.push({ value: t.name, label: t.name === STAR_REQUEST_TEMPLATE ? `${t.name} (star request)` : t.name }));
    if (keep && !opts.some((o) => o.value === keep)) opts.unshift({ value: keep, label: keep });
    return opts;
  };

  return (
    <ol className="flex flex-col gap-3">
      {steps.map((s, i) => {
        const n = i + 1;
        const preview = s.kind === "text" ? s.text : bodyOf(s.template);
        return (
          <li
            key={i}
            className={`rounded-xl border bg-white p-4 ${problemStep === n ? "border-rose-300" : "border-[#e2e8f0]"}`}
            aria-label={`Step ${n}`}
          >
            <div className="mb-3 flex items-center justify-between gap-2">
              <h3 className="text-sm font-bold text-ink">Step {n}</h3>
              {steps.length > 1 && !disabled ? (
                <button
                  type="button"
                  className="inline-flex items-center gap-1 text-xs font-bold text-rose-700 hover:underline"
                  onClick={() => onChange(steps.filter((_, k) => k !== i))}
                >
                  <Trash2 className="h-3.5 w-3.5" aria-hidden /> Remove
                </button>
              ) : null}
            </div>

            <div className="flex flex-wrap items-center gap-2 text-sm text-ink">
              <span>{i === 0 ? "Wait" : "Then wait"}</span>
              <input
                aria-label={`Step ${n} wait`}
                inputMode="numeric"
                className={`${INPUT_CLS} !w-20`}
                value={s.wait}
                disabled={disabled}
                onChange={(e) => set(i, { wait: e.target.value })}
              />
              <Select size="sm" className="w-28" value={s.unit} options={UNITS} disabled={disabled}
                onChange={(v) => set(i, { unit: v as WaitUnit })} />
              <span>, then send</span>
              <Select size="sm" className="w-36" value={s.kind} options={KINDS} disabled={disabled}
                onChange={(v) => set(i, { kind: v as DraftStep["kind"] })} />
            </div>

            <div className="mt-3 grid gap-3 md:grid-cols-[1fr_minmax(0,240px)]">
              <div className="flex flex-col gap-3">
                {s.kind === "text" ? (
                  <>
                    <label className="flex flex-col gap-1">
                      <span className="text-xs font-bold text-ink-muted">Message</span>
                      <textarea
                        className={`${INPUT_CLS} !h-24 py-2`}
                        value={s.text}
                        maxLength={MAX_TEXT + 50}
                        disabled={disabled}
                        onChange={(e) => set(i, { text: e.target.value })}
                      />
                    </label>
                    <div className="flex flex-col gap-1">
                      <span className="text-xs font-bold text-ink-muted">
                        Backup template (WhatsApp only lets your own text go to people who wrote in the last 24 hours)
                      </span>
                      <Select value={s.backup} options={templateOptions(approved, s.backup)} placeholder="Pick an approved template"
                        disabled={disabled} onChange={(v) => set(i, { backup: v })} />
                    </div>
                  </>
                ) : (
                  <div className="flex flex-col gap-1">
                    <span className="text-xs font-bold text-ink-muted">Template</span>
                    <Select value={s.template} options={templateOptions(approved, s.template)} placeholder="Pick an approved template"
                      disabled={disabled} onChange={(v) => set(i, { template: v })} />
                  </div>
                )}

                <label className="flex items-start gap-2 text-sm text-ink">
                  <input type="checkbox" className="mt-1" checked={s.canWait} disabled={disabled}
                    onChange={(e) => set(i, { canWait: e.target.checked })} />
                  <span>May wait for message hours and the daily limit</span>
                </label>
                <div className="flex flex-wrap items-center gap-2 text-sm text-ink">
                  <label className="flex items-center gap-2">
                    <input type="checkbox" checked={s.skipOn} disabled={disabled}
                      onChange={(e) => set(i, { skipOn: e.target.checked })} />
                    <span>Skip if</span>
                  </label>
                  <Select size="sm" className="w-48" value={s.skipTemplate} options={skipOptions(s.skipTemplate)} placeholder="Pick a template"
                    disabled={disabled || !s.skipOn} onChange={(v) => set(i, { skipTemplate: v })} />
                  <span>went to them in the last</span>
                  <input aria-label={`Step ${n} skip hours`} inputMode="numeric" className={`${INPUT_CLS} !w-16`} value={s.skipHours}
                    disabled={disabled || !s.skipOn} onChange={(e) => set(i, { skipHours: e.target.value })} />
                  <span>hours</span>
                </div>
              </div>

              <div aria-label={`Step ${n} preview`} className="rounded-xl bg-[#e7f6ef] p-3">
                <p className="mb-1 text-[11px] font-bold uppercase tracking-wide text-ink-muted">WhatsApp</p>
                <p className="whitespace-pre-wrap rounded-lg bg-white px-3 py-2 text-[13px] leading-snug text-ink shadow-sm">
                  {preview || <span className="text-ink-muted">The message shows here.</span>}
                </p>
              </div>
            </div>
          </li>
        );
      })}
      {!disabled && steps.length < MAX_STEPS ? (
        <li>
          <button type="button" className={BTN_SECONDARY} onClick={() => onChange([...steps, newStep()])}>
            <Plus className="h-4 w-4" aria-hidden /> Add step
          </button>
        </li>
      ) : null}
    </ol>
  );
}
