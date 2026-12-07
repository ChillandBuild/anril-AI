"use client";

import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import { createPortal } from "react-dom";
import { ChevronDown } from "lucide-react";
import { Select } from "@/components/ui/Select";
import { TickMark } from "@/components/ui/controls";
import { cn } from "@/lib/utils";
import type { CustomerGroup, FollowUpClock } from "@/lib/api";
import {
  SEGMENTS,
  SOURCES,
  segmentSummary,
  sourceSummary,
  stopSummary,
  type FollowUpDraft,
} from "./leadReplyLogic";

const LABEL = "font-label text-[11px] font-extrabold uppercase tracking-wider text-ink-muted";

function Row({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex justify-between gap-3">
      <span className="shrink-0 text-ink-muted">{label}</span>
      <span className="text-right font-bold">{value}</span>
    </div>
  );
}

/** A Meta Instant form the follow-up can be limited to. */
export type FormOption = { form_id: string; name: string; status: string | null };

export const CLOCK_LABEL: Record<FollowUpClock, string> = {
  last_reply: "The lead's last reply",
  our_last: "Our last message",
  both: "Both",
};

const CLOCK_HINT: Record<FollowUpClock, string> = {
  last_reply: "Only people who replied. Counts from their last message; a new message starts it over.",
  our_last: "Only people who haven't replied since our last message. If they reply first, they get nothing from it.",
  both: "Everyone. Counts from their last message or ours, whichever came last.",
};

/** A segmented control with a hint line under it. */
export function Segmented<T extends string>({
  label,
  value,
  options,
  hint,
  onChange,
}: {
  label: string;
  value: T;
  options: { value: T; label: string }[];
  hint: string;
  onChange: (v: T) => void;
}) {
  return (
    <div className="flex flex-col gap-1">
      <span className={LABEL}>{label}</span>
      <div role="group" aria-label={label} className="flex gap-0.5 rounded-[10px] border border-border bg-surface-mid p-[3px]">
        {options.map((o) => (
          <button
            key={o.value}
            type="button"
            aria-pressed={value === o.value}
            onClick={() => onChange(o.value)}
            className={cn(
              "h-7 flex-auto whitespace-nowrap rounded-lg px-2 text-xs font-bold",
              value === o.value ? "bg-white text-ink shadow-sm" : "text-ink-secondary",
            )}
          >
            {o.label}
          </button>
        ))}
      </div>
      <p className="text-xs text-ink-muted">{hint}</p>
    </div>
  );
}

// Short labels for the one-line switch; the hint under it and the read view say it in full.
const CLOCK_SHORT: Record<FollowUpClock, string> = { last_reply: "Their reply", our_last: "Our message", both: "Both" };

/** "Clock starts": what the first wait counts from. Used by Lead Reply and campaign editors. */
export function ClockPicker({ value, onChange }: { value: FollowUpClock; onChange: (v: FollowUpClock) => void }) {
  return (
    <Segmented
      label="Clock starts"
      value={value}
      onChange={onChange}
      hint={CLOCK_HINT[value]}
      options={(["last_reply", "our_last", "both"] as const).map((v) => ({ value: v, label: CLOCK_SHORT[v] }))}
    />
  );
}

function formsSummary(draft: FollowUpDraft, forms: FormOption[]): string {
  if (draft.formIds.length === 0) return "All forms";
  return draft.formIds.map((id) => forms.find((f) => f.form_id === id)?.name ?? "A form").join(", ");
}

export function ReadWho({
  draft,
  groupName,
  extraRows,
  forms = [],
  showSources = true,
}: {
  draft: FollowUpDraft;
  groupName: string | null;
  extraRows?: { label: string; value: string }[];
  forms?: FormOption[];
  /** Campaign follow-ups have no Lead sources: the broadcast already picks the people. */
  showSources?: boolean;
}) {
  return (
    <div className="flex flex-col gap-2.5 text-[13px]">
      <span className={LABEL}>Who gets it</span>
      {extraRows?.map((r) => (
        <Row key={r.label} label={r.label} value={r.value} />
      ))}
      {!extraRows && <Row label="Clock starts" value={CLOCK_LABEL[draft.clock]} />}
      <Row label="Lead type" value={segmentSummary(draft.segments)} />
      {showSources && <Row label="Sources" value={sourceSummary(draft.sources)} />}
      {showSources && draft.sources.includes("instant_forms") && <Row label="Instant forms" value={formsSummary(draft, forms)} />}
      <Row label="Group" value={draft.groupId ? groupName ?? "A group" : "Any"} />
      <Row label="Skips" value={stopSummary(draft.stopBooked, draft.stopLost)} />
    </div>
  );
}

type PickRow = { key: string; label: string; hint: string; on: boolean; pick: () => void };

/** A button showing the summary that opens a list of ticks. Closes on an outside click, Escape or Done. */
function MultiPick({ title, summary, rows }: { title: string; summary: string; rows: PickRow[] }) {
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState<{ left: number; width: number; top?: number; bottom?: number; maxH: number } | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);

  // The list is drawn on top of the page (fixed, outside the card), so no card or panel can cut it off.
  // It opens below the field, or above it when there isn't room, and its Done button always shows.
  const place = useCallback(() => {
    const r = trigger.current?.getBoundingClientRect();
    if (!r) return;
    const footer = 52;
    const below = window.innerHeight - r.bottom - 12;
    const above = r.top - 12;
    const fit = (space: number) => Math.max(140, Math.min(320, space - footer));
    if (below >= 260 || below >= above) setPos({ left: r.left, width: r.width, top: r.bottom + 4, maxH: fit(below) });
    else setPos({ left: r.left, width: r.width, bottom: window.innerHeight - r.top + 4, maxH: fit(above) });
  }, []);

  useEffect(() => {
    if (!open) return;
    place();
    const onDown = (e: MouseEvent) => {
      const t = e.target as Node;
      if (!box.current?.contains(t) && !panel.current?.contains(t)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    window.addEventListener("resize", place);
    window.addEventListener("scroll", place, true);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
      window.removeEventListener("resize", place);
      window.removeEventListener("scroll", place, true);
    };
  }, [open, place]);

  return (
    <div ref={box} className="relative flex flex-col gap-1">
      <span className={LABEL}>{title}</span>
      <button
        ref={trigger}
        type="button"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={title}
        onClick={() => setOpen((o) => !o)}
        className={cn(
          "flex h-9 items-center justify-between gap-2 rounded-[10px] border bg-white px-2.5 text-left text-[13px] font-semibold text-ink",
          open ? "border-primary ring-[3px] ring-primary/15" : "border-border hover:border-slate-300",
        )}
      >
        <span className="truncate">{summary}</span>
        <ChevronDown size={16} aria-hidden className={cn("shrink-0 text-ink-muted transition-transform", open && "rotate-180 text-primary")} />
      </button>
      {open &&
        pos &&
        createPortal(
          <div
            ref={panel}
            role="listbox"
            aria-multiselectable="true"
            aria-label={title}
            style={{ position: "fixed", left: pos.left, width: pos.width, top: pos.top, bottom: pos.bottom }}
            className="z-dialog flex flex-col rounded-xl border border-border bg-white shadow-[0_8px_24px_rgba(10,21,40,0.14)]"
          >
            <div style={{ maxHeight: pos.maxH }} className="flex flex-col overflow-y-auto p-1.5">
              {rows.map((r) => (
                <button
                  key={r.key}
                  type="button"
                  role="option"
                  aria-selected={r.on}
                  onClick={r.pick}
                  className={cn(
                    // shrink-0: a long name wraps onto a second line and the row grows, never overlaps
                    "flex min-h-[38px] shrink-0 items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-left text-[13px] font-semibold leading-snug text-ink",
                    r.on ? "bg-primary-50" : "hover:bg-surface-mid",
                  )}
                >
                  <TickMark checked={r.on} />
                  <span className="min-w-0 flex-1 break-words">{r.label}</span>
                  {r.hint && <span className="shrink-0 text-xs font-medium text-ink-muted">{r.hint}</span>}
                </button>
              ))}
            </div>
            <div className="flex shrink-0 justify-end border-t border-border-subtle px-2.5 py-1.5">
              <button type="button" onClick={() => setOpen(false)} className="h-[30px] rounded-lg bg-on-surface px-3 text-xs font-bold text-white">
                Done
              </button>
            </div>
          </div>,
          document.body,
        )}
    </div>
  );
}

function toggle<T>(list: T[], item: T): T[] {
  return list.includes(item) ? list.filter((x) => x !== item) : [...list, item];
}

export function EditWho({
  draft,
  groups,
  saving,
  onChange,
  onCancel,
  onSave,
  extra,
  forms = [],
  showSources = true,
}: {
  draft: FollowUpDraft;
  groups: CustomerGroup[];
  saving: boolean;
  onChange: (patch: Partial<FollowUpDraft>) => void;
  onCancel: () => void;
  onSave: () => void;
  extra?: ReactNode;
  forms?: FormOption[];
  /** Campaign follow-ups have no Lead sources: the broadcast already picks the people. */
  showSources?: boolean;
}) {
  const segRows: PickRow[] = SEGMENTS.map((s) => ({
    key: s.key,
    label: s.label,
    hint: "",
    on: draft.segments.includes(s.key),
    pick: () => {
      const next = toggle(draft.segments, s.key);
      onChange({ segments: SEGMENTS.map((x) => x.key).filter((k) => next.includes(k)) });
    },
  }));
  const every = draft.sources.length === 0;
  const srcRows: PickRow[] = [
    { key: "every", label: "Every source", hint: "no limit", on: every, pick: () => onChange({ sources: [], formIds: [] }) },
  ];
  for (const s of SOURCES) {
    const on = draft.sources.includes(s.key);
    srcRows.push({
      key: s.key,
      label: s.label,
      hint: s.hint,
      on,
      pick: () => {
        const next = toggle(draft.sources, s.key);
        const patch: Partial<FollowUpDraft> = { sources: SOURCES.map((x) => x.key).filter((k) => next.includes(k)) };
        if (s.key === "instant_forms" && on) patch.formIds = [];
        onChange(patch);
      },
    });
  }
  // Instant forms get their own field under Lead sources, shown once Instant forms is ticked.
  const showForms = showSources && draft.sources.includes("instant_forms");
  const formRows: PickRow[] = [
    { key: "all-forms", label: "All forms", hint: "", on: draft.formIds.length === 0, pick: () => onChange({ formIds: [] }) },
    ...forms.map((f) => ({
      key: `form-${f.form_id}`,
      label: f.name,
      hint: f.status && f.status !== "ACTIVE" ? f.status.toLowerCase() : "",
      on: draft.formIds.includes(f.form_id),
      pick: () => onChange({ formIds: toggle(draft.formIds, f.form_id) }),
    })),
  ];
  const stops = [
    { key: "booked", label: "Booked or Came / Paid", on: draft.stopBooked, pick: () => onChange({ stopBooked: !draft.stopBooked }) },
    { key: "lost", label: "Lost", on: draft.stopLost, pick: () => onChange({ stopLost: !draft.stopLost }) },
  ];

  return (
    <div className="flex flex-col gap-3">
      <label className="flex flex-col gap-1">
        <span className={LABEL}>Name</span>
        <input
          type="text"
          value={draft.name}
          onChange={(e) => onChange({ name: e.target.value })}
          className="h-9 rounded-[10px] border border-border bg-white px-2.5 text-[13px] font-semibold focus:border-primary focus:outline-none"
        />
      </label>

      {extra}

      <MultiPick title="Lead type" summary={segmentSummary(draft.segments)} rows={segRows} />
      {showSources && <MultiPick title="Lead sources" summary={sourceSummary(draft.sources)} rows={srcRows} />}
      {showForms &&
        (forms.length > 0 ? (
          <MultiPick title="Instant forms" summary={formsSummary(draft, forms)} rows={formRows} />
        ) : (
          <div className="flex flex-col gap-1">
            <span className={LABEL}>Instant forms</span>
            <p className="rounded-[10px] border border-dashed border-border bg-surface-mid px-2.5 py-2 text-xs leading-relaxed text-ink-secondary">
              No forms yet. Turn on Instant form leads in Meta Ads and your forms show here.{" "}
              <Link href="/dashboard/meta-ads/instant-forms" className="font-bold text-primary hover:underline">
                Open Instant forms
              </Link>
            </p>
          </div>
        ))}

      <label className="flex flex-col gap-1">
        <span className={LABEL}>Only people in group</span>
        <Select
          aria-label="Only people in group"
          value={draft.groupId}
          onChange={(v) => onChange({ groupId: v })}
          className="h-9"
          options={[{ value: "", label: "Any group" }, ...groups.map((g) => ({ value: g.id, label: g.name }))]}
        />
      </label>

      <div className="flex flex-col gap-0.5">
        <span className={cn(LABEL, "mb-0.5")}>Skip if the lead is</span>
        {stops.map((r) => (
          <button
            key={r.key}
            type="button"
            role="checkbox"
            aria-checked={r.on}
            onClick={r.pick}
            className="flex min-h-[34px] items-center gap-2.5 text-left text-[13px] font-semibold"
          >
            <TickMark checked={r.on} />
            {r.label}
          </button>
        ))}
      </div>

      <div className="mt-0.5 flex gap-2">
        <button type="button" onClick={onCancel} className="h-9 flex-1 rounded-[10px] border border-border bg-white text-[13px] font-bold">
          Cancel
        </button>
        <button
          type="button"
          onClick={onSave}
          disabled={saving}
          className="h-9 flex-[1.4] rounded-[10px] bg-primary text-[13px] font-bold text-white hover:bg-primary-900 disabled:opacity-60"
        >
          {saving ? "Saving…" : "Save follow-up"}
        </button>
      </div>
    </div>
  );
}
