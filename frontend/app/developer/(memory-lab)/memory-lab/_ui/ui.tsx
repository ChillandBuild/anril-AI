"use client";
// Shared pieces of every Memory Lab page. Status is always words + icon + colour, never colour alone.
import { useId, useState, type ReactNode } from "react";
import {
  AlertTriangle, Ban, CheckCircle2, ChevronDown, CircleDashed, CircleHelp, CircleSlash, FlaskConical, Info,
  MinusCircle, MousePointerClick, PencilLine, Plug, Radio, Sparkles, XCircle, type LucideIcon,
} from "lucide-react";
import type { ChatSource, Confidence, Grade, Metric, Provenance, Severity, StageStatus } from "@/lib/memory-lab/contract";
import {
  CHAT_SOURCE_HELP, CHAT_SOURCE_LABEL, CONFIDENCE_LABEL, GRADE_LABEL, PROVENANCE_HELP, PROVENANCE_LABEL, SEVERITY_LABEL, STATUS_LABEL,
} from "@/lib/memory-lab/labels";
import { formatMetric } from "@/lib/memory-lab/metrics";

const GOOD = "bg-emerald-50 text-emerald-800 ring-emerald-200";
const BAD = "bg-rose-50 text-rose-800 ring-rose-200";
const WARN = "bg-amber-50 text-amber-800 ring-amber-200";
const MUTE = "bg-slate-50 text-slate-600 ring-slate-200";
const TEAL = "bg-primary-light text-primary-dark ring-primary-200";

export function Badge({ tone = MUTE, Icon, title, children }: { tone?: string; Icon?: LucideIcon; title?: string; children: ReactNode }) {
  return (
    <span title={title} className={`inline-flex items-center gap-1 whitespace-nowrap rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset ${tone}`}>
      {Icon && <Icon size={12} aria-hidden />}
      {children}
    </span>
  );
}

export const STATUS_STYLE: Record<StageStatus, { tone: string; Icon: LucideIcon }> = {
  passed: { tone: GOOD, Icon: CheckCircle2 },
  failed: { tone: BAD, Icon: XCircle },
  warning: { tone: WARN, Icon: AlertTriangle },
  skipped: { tone: MUTE, Icon: CircleSlash },
  not_instrumented: { tone: MUTE, Icon: CircleDashed },
  not_applicable: { tone: MUTE, Icon: MinusCircle },
};
export function StatusBadge({ status }: { status: StageStatus }) {
  const s = STATUS_STYLE[status];
  return <Badge tone={s.tone} Icon={s.Icon}>{STATUS_LABEL[status]}</Badge>;
}

const GRADES: Record<Grade, { tone: string; Icon: LucideIcon }> = {
  passed: { tone: GOOD, Icon: CheckCircle2 }, failed: { tone: BAD, Icon: XCircle },
  partial: { tone: WARN, Icon: AlertTriangle }, not_evaluated: { tone: MUTE, Icon: CircleHelp },
};
export function GradeBadge({ grade }: { grade: Grade }) {
  return <Badge tone={GRADES[grade].tone} Icon={GRADES[grade].Icon}>{GRADE_LABEL[grade]}</Badge>;
}

const SEVERITIES: Record<Severity, { tone: string; Icon: LucideIcon }> = {
  critical: { tone: BAD, Icon: Ban }, high: { tone: BAD, Icon: AlertTriangle },
  medium: { tone: WARN, Icon: AlertTriangle }, low: { tone: MUTE, Icon: Info },
};
export function SeverityBadge({ severity }: { severity: Severity }) {
  return <Badge tone={SEVERITIES[severity].tone} Icon={SEVERITIES[severity].Icon}>{SEVERITY_LABEL[severity]}</Badge>;
}

const CONFIDENCES: Record<Confidence, { tone: string; Icon: LucideIcon }> = {
  confirmed: { tone: TEAL, Icon: CheckCircle2 }, suspected: { tone: WARN, Icon: CircleHelp },
  insufficient_evidence: { tone: MUTE, Icon: CircleDashed },
};
export function ConfidenceBadge({ confidence }: { confidence: Confidence }) {
  return <Badge tone={CONFIDENCES[confidence].tone} Icon={CONFIDENCES[confidence].Icon}>{CONFIDENCE_LABEL[confidence]}</Badge>;
}

const PROVENANCES: Record<Provenance, { tone: string; Icon: LucideIcon }> = {
  offline_simulated: { tone: "bg-sky-50 text-sky-800 ring-sky-200", Icon: FlaskConical },
  real_model: { tone: TEAL, Icon: Sparkles },
  production: { tone: GOOD, Icon: Radio },
  synthetic_demo: { tone: "bg-violet-50 text-violet-800 ring-violet-200", Icon: FlaskConical },
};
export function ProvenanceBadge({ provenance }: { provenance: Provenance }) {
  const p = PROVENANCES[provenance];
  return <Badge tone={p.tone} Icon={p.Icon} title={PROVENANCE_HELP[provenance]}>{PROVENANCE_LABEL[provenance]}</Badge>;
}

const CHAT_SOURCES: Record<ChatSource | "none", { tone: string; Icon: LucideIcon }> = {
  playground: { tone: WARN, Icon: MousePointerClick }, connected_api: { tone: GOOD, Icon: Plug },
  test_set: { tone: MUTE, Icon: PencilLine }, none: { tone: MUTE, Icon: CircleDashed },
};
export function ChatSourceBadge({ source }: { source: ChatSource | null }) {
  const key = source ?? "none";
  return <Badge tone={CHAT_SOURCES[key].tone} Icon={CHAT_SOURCES[key].Icon} title={CHAT_SOURCE_HELP[key]}>{CHAT_SOURCE_LABEL[key]}</Badge>;
}

export function Panel({ title, note, action, children, className = "" }: {
  title?: string; note?: ReactNode; action?: ReactNode; children: ReactNode; className?: string;
}) {
  return (
    <section className={`min-w-0 rounded-card border border-border bg-white p-4 shadow-sm ${className}`}>
      {(title || action) && (
        <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
          <div>
            {title && <h2 className="text-base font-semibold text-ink">{title}</h2>}
            {note && <p className="mt-0.5 text-sm text-ink-secondary">{note}</p>}
          </div>
          {action}
        </div>
      )}
      {children}
    </section>
  );
}

/** Something is missing or wrong, said plainly. */
export function Note({ tone = "info", title, children }: { tone?: "info" | "warn" | "bad"; title?: string; children: ReactNode }) {
  const style = { info: "bg-slate-50 text-ink-secondary", warn: "bg-amber-50 text-amber-900", bad: "bg-rose-50 text-rose-900" }[tone];
  const Icon = { info: Info, warn: AlertTriangle, bad: XCircle }[tone];
  return (
    <div role={tone === "bad" ? "alert" : "note"} className={`flex gap-2 rounded-lg p-3 text-sm ${style}`}>
      <Icon size={16} className="mt-0.5 shrink-0" aria-hidden />
      <div className="min-w-0">{title && <p className="font-semibold">{title}</p>}{children}</div>
    </div>
  );
}

/** A value, or the honest reason there is none. */
export function Value({ v, missing = "Not recorded" }: { v: ReactNode | null | undefined; missing?: string }) {
  return v === null || v === undefined || v === "" ? <span className="text-ink-muted">{missing}</span> : <>{v}</>;
}

export function Facts({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl className="grid grid-cols-[minmax(7rem,auto)_1fr] gap-x-4 gap-y-1.5 text-sm">
      {rows.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-ink-muted">{k}</dt>
          <dd className="min-w-0 break-words text-ink"><Value v={v} /></dd>
        </div>
      ))}
    </dl>
  );
}

/** Model output and stored values always go through here as plain text: React escapes it, nothing is run as HTML. */
export function RawText({ children }: { children: string }) {
  return <pre className="max-h-72 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-surface-mid p-3 font-mono text-xs leading-relaxed text-ink">{children}</pre>;
}

/** The exact quotes, marked where they appear in the message. A quote that is not in the text marks nothing. */
export function Highlighted({ text, quotes }: { text: string; quotes: (string | null)[] }) {
  const spans = quotes
    .filter((q): q is string => Boolean(q))
    .map((q) => ({ from: text.indexOf(q), to: text.indexOf(q) + q.length }))
    .filter((s) => s.from >= 0)
    .sort((a, b) => a.from - b.from);
  const out: ReactNode[] = [];
  let at = 0;
  for (const s of spans) {
    if (s.to <= at) continue;
    const from = Math.max(s.from, at);
    out.push(text.slice(at, from), <mark key={from} className="rounded bg-amber-200/70 px-0.5 text-ink">{text.slice(from, s.to)}</mark>);
    at = s.to;
  }
  out.push(text.slice(at));
  return <>{out}</>;
}

export function MetricTile({ metric, onOpen }: { metric: Metric; onOpen?: (m: Metric) => void }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const missing = metric.numerator === null;
  const failing = metric.failingCaseIds.length;
  return (
    <div data-metric={metric.id} className="flex flex-col rounded-card border border-border bg-white p-4 shadow-sm">
      <div className="flex items-start justify-between gap-2">
        <p className="text-sm font-medium text-ink-secondary">{metric.label}</p>
        <button
          type="button" aria-expanded={open} aria-controls={id} onClick={() => setOpen(!open)}
          aria-label={`How ${metric.label} is counted`}
          className="-mr-1 -mt-1 rounded p-1 text-ink-muted hover:bg-surface-mid hover:text-ink"
        >
          <ChevronDown size={16} aria-hidden className={open ? "rotate-180" : ""} />
        </button>
      </div>
      <p className={`mt-1 font-bold tabular-nums ${missing ? "text-base text-ink-muted" : "text-2xl text-ink"}`}>{formatMetric(metric)}</p>
      <p className="mt-0.5 text-xs text-ink-muted">
        {missing ? metric.missingReason : metric.unit === "ratio" ? `${metric.numerator} of ${metric.denominator}` : " "}
      </p>
      {onOpen && failing > 0 && (
        <button type="button" onClick={() => onOpen(metric)} className="mt-2 self-start text-sm font-medium text-primary underline-offset-2 hover:underline">
          See the {failing} that did not pass
        </button>
      )}
      <div id={id} hidden={!open} className="mt-3 border-t border-border pt-3">
        <p className="mb-2 text-sm text-ink-secondary">{metric.definition}</p>
        <Facts rows={[
          ["Numerator", metric.numerator],
          ["Denominator", metric.unit === "ratio" ? metric.denominator : "Not a ratio"],
          ["Source", metric.source],
          ["Kind", PROVENANCE_LABEL[metric.provenance]],
        ]} />
      </div>
    </div>
  );
}

export const inputClass = "rounded-lg border border-border bg-white px-2.5 py-1.5 text-sm text-ink focus:outline-none focus:ring-2 focus:ring-primary";
export const buttonClass = "inline-flex items-center gap-1.5 rounded-lg border border-border bg-white px-3 py-1.5 text-sm font-medium text-ink transition-colors hover:bg-surface-mid disabled:cursor-not-allowed disabled:text-ink-muted disabled:opacity-60";

export function SelectField({ label, value, onChange, options, className = "" }: {
  label: string; value: string; onChange: (v: string) => void; options: { value: string; label: string }[]; className?: string;
}) {
  return (
    <label className={`flex min-w-0 flex-col gap-1 text-xs font-medium text-ink-secondary ${className}`}>
      {label}
      <select value={value} onChange={(e) => onChange(e.target.value)} className={`${inputClass} w-full font-normal`}>
        {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
    </label>
  );
}
