"use client";

import type { ReactNode } from "react";
import { Check, Plus, X } from "lucide-react";
import { Select, type SelectOption } from "@/components/ui/Select";
import { cn } from "@/lib/utils";
import type { WabaTemplate } from "@/lib/api";
import {
  MAX_STEPS,
  PRESETS,
  cumulativeMinutes,
  effectiveKind,
  formatSpan,
  isInsideWindow,
  leadReplyOriginFor,
  newStep,
  placeholderCount,
  waitToMinutes,
  type DraftStep,
  type LadderOrigin,
  type StepKind,
  type WaitUnit,
} from "./leadReplyLogic";

const KINDS: { key: StepKind; label: string }[] = [
  { key: "ai", label: "AI writes it" },
  { key: "text", label: "Your text" },
  { key: "template", label: "Template" },
];
const AI_EXAMPLE = "Hi Priya, just checking in on the course details you asked about. Shall I send you the fee list?";
const LATE_TIP = "After 24 hours WhatsApp allows only an approved template";

function msgLabel(kind: StepKind, template: string): string {
  return kind === "ai" ? "AI writes it" : kind === "text" ? "Your text" : `Template: ${template || "not picked"}`;
}

/** The vertical line with the numbered dot, down the left of every step. */
function Rail({ n, last }: { n: number; last: boolean }) {
  return (
    <div className="flex w-[26px] shrink-0 flex-col items-center self-stretch">
      <span className="h-2.5 w-0.5 bg-emerald-200" />
      <span className="flex h-[26px] w-[26px] items-center justify-center rounded-full bg-emerald-100 text-xs font-extrabold text-emerald-800">
        {n}
      </span>
      <span className={cn("w-0.5 flex-1", last ? "bg-transparent" : "bg-emerald-100")} />
    </div>
  );
}

function WindowPill({ cum, long, after }: { cum: number; long?: boolean; after?: string }) {
  const inside = isInsideWindow(cum);
  const state = inside ? "inside 24 h" : "template only";
  return (
    <span
      className={cn(
        "rounded-full px-2 py-0.5 text-[11px] font-bold",
        long && "rounded-lg px-2.5 py-1 text-xs",
        inside ? "bg-emerald-100 text-emerald-800" : "bg-orange-100 text-orange-800",
      )}
    >
      {long ? `Goes ${formatSpan(cum)} after ${after} · ${state}` : `${formatSpan(cum)} in · ${state}`}
    </span>
  );
}

function LadderTop({ count, label }: { count: number; label: string }) {
  return (
    <div className="flex items-center gap-2.5">
      <span className="flex h-[26px] w-[26px] shrink-0 items-center justify-center rounded-full bg-emerald-600 text-white">
        <Check size={13} strokeWidth={3} aria-hidden />
      </span>
      <span className="text-[13px] font-semibold text-ink-secondary">{label}</span>
      <span className="ml-auto rounded-md bg-surface-mid px-2 py-0.5 text-xs font-bold">
        {count} {count === 1 ? "step" : "steps"}
      </span>
    </div>
  );
}

const cumOf = (steps: DraftStep[]) => cumulativeMinutes(steps.map((s) => waitToMinutes(s.wait, s.unit)));
const afterText = (i: number, origin: LadderOrigin) => (i === 0 ? origin.after : `after step ${i}`);

/** The last node of a ladder: what happens once every step has run. */
function LadderFooter({ text }: { text: string }) {
  return (
    <div className="flex items-center gap-2.5">
      <span className="flex h-[26px] w-[26px] shrink-0 items-center justify-center rounded-full bg-surface-mid text-ink-secondary">
        <Check size={13} strokeWidth={3} aria-hidden />
      </span>
      <span className="text-[13px] text-ink-secondary">{text}</span>
    </div>
  );
}

export function ReadLadder({ steps, origin = leadReplyOriginFor("both") }:{ steps: DraftStep[]; origin?: LadderOrigin }) {
  const cum = cumOf(steps);
  return (
    <div className="flex flex-col gap-2.5">
      <LadderTop count={steps.length} label={origin.top} />
      {steps.map((st, i) => {
        const kind = effectiveKind(st.kind, cum[i]);
        const mins = waitToMinutes(st.wait, st.unit) ?? 0;
        return (
          <div key={i} className="flex gap-2.5">
            <Rail n={i + 1} last={i === steps.length - 1} />
            <div className="mt-2 flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border border-border-subtle bg-surface-mid/30 px-3.5 py-2.5">
              <span className="text-sm font-extrabold">Step {i + 1}</span>
              <span className="rounded-md border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-[13px] font-bold text-emerald-800">
                Wait {formatSpan(mins)}
              </span>
              <span className="text-[13px] text-ink-secondary">{afterText(i, origin)}</span>
              <span aria-hidden className="text-slate-400">·</span>
              <span className="text-[13px] font-bold">{msgLabel(kind, st.template)}</span>
              <span className="ml-auto"><WindowPill cum={cum[i]} after={origin.pillAfter} /></span>
              {kind === "text" && st.text && (
                <span className="basis-full truncate text-[13px] text-ink-secondary">&ldquo;{st.text}&rdquo;</span>
              )}
            </div>
          </div>
        );
      })}
      {origin.footer && <LadderFooter text={origin.footer} />}
    </div>
  );
}

function templateOptions(templates: WabaTemplate[], current: string, blank?: string): SelectOption[] {
  const list: SelectOption[] = templates.map((t) => {
    const multi = placeholderCount(t.body_text) >= 2;
    return { value: t.name, label: `${t.name}${multi ? " (multi-variable, not supported)" : ""}`, disabled: multi };
  });
  if (current && !templates.some((t) => t.name === current)) {
    list.unshift({ value: current, label: `${current} (not approved)` });
  }
  return blank ? [{ value: "", label: blank }, ...list] : list;
}

function EditStepCard({
  n,
  step,
  cum,
  templates,
  canRemove,
  origin,
  onChange,
  onRemove,
}: {
  n: number;
  step: DraftStep;
  cum: number;
  templates: WabaTemplate[];
  canRemove: boolean;
  origin: LadderOrigin;
  onChange: (patch: Partial<DraftStep>) => void;
  onRemove: () => void;
}) {
  const badWait = waitToMinutes(step.wait, step.unit) === null;
  const inside = isInsideWindow(cum);
  const kind = effectiveKind(step.kind, cum);

  return (
    <div
      className={cn(
        "relative mt-2 flex min-w-0 flex-1 flex-col gap-2.5 rounded-xl border bg-surface-mid/30 px-3.5 py-3",
        badWait ? "border-red-300" : "border-border",
      )}
    >
      <div className="flex flex-wrap items-center justify-between gap-2 pr-8">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-sm font-extrabold">Step {n}</span>
          <span className="text-[13px] text-ink-secondary">Wait</span>
          <input
            type="text"
            inputMode="numeric"
            aria-label={`Step ${n} wait`}
            value={step.wait}
            onChange={(e) => onChange({ wait: e.target.value.replace(/\D/g, "").slice(0, 5) })}
            className={cn(
              "h-8 w-12 rounded-lg border bg-white text-center text-sm font-bold focus:border-primary focus:outline-none",
              badWait ? "border-red-400" : "border-border",
            )}
          />
          <Select
            size="sm"
            aria-label={`Step ${n} unit`}
            value={step.unit}
            onChange={(v) => onChange({ unit: v as WaitUnit })}
            className="w-[110px]"
            options={[
              { value: "minutes", label: "minutes" },
              { value: "hours", label: "hours" },
              { value: "days", label: "days" },
            ]}
          />
          <span className="text-[13px] text-ink-secondary">{afterText(n - 1, origin)}</span>
        </div>
        {canRemove && (
          <button
            type="button"
            aria-label={`Remove step ${n}`}
            onClick={onRemove}
            className="absolute right-2.5 top-2.5 flex h-7 w-7 items-center justify-center rounded-lg text-ink-muted hover:bg-surface-mid hover:text-ink"
          >
            <X size={15} aria-hidden />
          </button>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-1.5">
        {PRESETS.map((p) => {
          const on = step.wait === p.wait && step.unit === p.unit;
          return (
            <button
              key={p.label}
              type="button"
              onClick={() => onChange({ wait: p.wait, unit: p.unit })}
              className={cn(
                "h-7 rounded-lg border px-2 text-xs font-semibold",
                on ? "border-emerald-600 bg-emerald-600 text-white" : "border-border bg-white text-ink-secondary hover:border-slate-300",
              )}
            >
              {p.label}
            </button>
          );
        })}
        <span className="ml-auto">
          <WindowPill cum={cum} long after={origin.pillAfter} />
        </span>
      </div>
      {badWait && <p className="text-xs text-red-700">Enter a whole number. The longest wait is 30 days.</p>}

      <div className="flex flex-wrap items-start gap-2.5">
        <div role="group" aria-label={`Step ${n} message`} className="inline-flex gap-0.5 rounded-[10px] border border-border bg-surface-mid p-[3px]">
          {KINDS.map((k) => {
            const disabled = !inside && k.key !== "template";
            const sel = kind === k.key;
            return (
              <button
                key={k.key}
                type="button"
                aria-pressed={sel}
                disabled={disabled}
                title={disabled ? LATE_TIP : undefined}
                onClick={() => onChange({ kind: k.key })}
                className={cn(
                  "h-7 rounded-lg px-2.5 text-xs font-bold disabled:cursor-not-allowed",
                  sel ? "bg-white text-ink shadow-sm" : disabled ? "text-slate-400" : "text-ink-secondary",
                )}
              >
                {k.label}
              </button>
            );
          })}
        </div>

        <div className="flex min-w-0 flex-1 basis-[300px] flex-col gap-2">
          {kind === "ai" && (
            <div className="rounded-xl rounded-bl-[4px] border border-[#c6ecd5] bg-[#e7f8ee] px-2.5 py-1.5 text-[13px] leading-snug">
              <span className="block text-[11px] font-extrabold text-emerald-800">Example of what Anril writes</span>
              {AI_EXAMPLE}
            </div>
          )}
          {kind === "text" && (
            <textarea
              aria-label={`Step ${n} message text`}
              rows={2}
              value={step.text}
              onChange={(e) => onChange({ text: e.target.value })}
              placeholder="Hi! Just checking if you still need help with your enquiry."
              className="w-full resize-y rounded-[10px] border border-border bg-white px-2.5 py-1.5 text-[13px] focus:border-primary focus:outline-none"
            />
          )}
          {kind === "template" && (
            <Select
              size="sm"
              aria-label={`Step ${n} approved template`}
              value={step.template}
              onChange={(v) => onChange({ template: v })}
              placeholder="Pick an approved template…"
              options={templateOptions(templates, step.template)}
            />
          )}
          {inside && kind !== "template" && (
            <label className="flex flex-wrap items-center gap-1.5">
              <span className="text-xs text-ink-secondary">{origin.backupLabel}</span>
              <Select
                size="sm"
                aria-label={`Step ${n} approved message if too late`}
                value={step.backup}
                onChange={(v) => onChange({ backup: v })}
                className="w-auto min-w-[180px]"
                options={templateOptions(templates, step.backup, "No backup (skip it)")}
              />
            </label>
          )}
          {inside && kind !== "template" && origin.reachNote && (
            <p className="text-xs text-ink-muted">{origin.reachNote}</p>
          )}
        </div>
      </div>
    </div>
  );
}

export function EditLadder({
  steps,
  templates,
  onChange,
  origin = leadReplyOriginFor("both"),
}: {
  steps: DraftStep[];
  templates: WabaTemplate[];
  onChange: (steps: DraftStep[]) => void;
  origin?: LadderOrigin;
}): ReactNode {
  const cum = cumOf(steps);
  const patch = (i: number, p: Partial<DraftStep>) => onChange(steps.map((s, j) => (j === i ? { ...s, ...p } : s)));
  return (
    <div className="flex flex-col gap-2.5">
      <LadderTop count={steps.length} label={origin.top} />
      {steps.map((st, i) => (
        <div key={i} className="flex gap-2.5">
          <Rail n={i + 1} last={false} />
          <EditStepCard
            n={i + 1}
            step={st}
            cum={cum[i]}
            templates={templates}
            canRemove={steps.length > 1}
            origin={origin}
            onChange={(p) => patch(i, p)}
            onRemove={() => onChange(steps.filter((_, j) => j !== i))}
          />
        </div>
      ))}
      {steps.length < MAX_STEPS && (
        <div className="mt-1 flex items-center gap-2.5">
          <span className="flex h-[26px] w-[26px] shrink-0 items-center justify-center rounded-full border border-dashed border-emerald-400 bg-white text-emerald-600">
            <Plus size={12} aria-hidden />
          </span>
          <button
            type="button"
            onClick={() => onChange([...steps, newStep()])}
            className="h-8 rounded-[10px] border border-dashed border-emerald-300 bg-emerald-50 px-3 text-[13px] font-bold text-emerald-700"
          >
            Add step {steps.length + 1} (up to {MAX_STEPS})
          </button>
        </div>
      )}
      {origin.footer && <LadderFooter text={origin.footer} />}
    </div>
  );
}
