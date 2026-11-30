"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { ChevronDown } from "lucide-react";
import { Select } from "@/components/ui/Select";
import { TickMark } from "@/components/ui/controls";
import { cn } from "@/lib/utils";
import type { CustomerGroup } from "@/lib/api";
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
      <span className="text-ink-muted">{label}</span>
      <span className="text-right font-bold">{value}</span>
    </div>
  );
}

export function ReadWho({
  draft,
  groupName,
  extraRows,
}: {
  draft: FollowUpDraft;
  groupName: string | null;
  extraRows?: { label: string; value: string }[];
}) {
  return (
    <div className="flex flex-col gap-2.5 text-[13px]">
      <span className={LABEL}>Who gets it</span>
      {extraRows?.map((r) => (
        <Row key={r.label} label={r.label} value={r.value} />
      ))}
      <Row label="Lead type" value={segmentSummary(draft.segments)} />
      <Row label="Sources" value={sourceSummary(draft.sources)} />
      <Row label="Group" value={draft.groupId ? groupName ?? "A group" : "Any"} />
      <Row label="Skips" value={stopSummary(draft.stopBooked, draft.stopLost)} />
    </div>
  );
}

type PickRow = { key: string; label: string; hint: string; on: boolean; pick: () => void };

/** A button showing the summary that opens a list of ticks. Closes on an outside click, Escape or Done. */
function MultiPick({ title, summary, rows }: { title: string; summary: string; rows: PickRow[] }) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    <div ref={box} className="relative flex flex-col gap-1">
      <span className={LABEL}>{title}</span>
      <button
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
      {open && (
        <div
          role="listbox"
          aria-multiselectable="true"
          aria-label={title}
          className="absolute left-0 right-0 top-full z-20 mt-1 flex max-h-[330px] flex-col overflow-y-auto rounded-xl border border-border bg-white p-1.5 shadow-[0_8px_24px_rgba(10,21,40,0.14)]"
        >
          {rows.map((r) => (
            <button
              key={r.key}
              type="button"
              role="option"
              aria-selected={r.on}
              onClick={r.pick}
              className={cn(
                "flex min-h-[38px] items-center gap-2.5 rounded-lg px-2.5 text-left text-[13px] font-semibold text-ink",
                r.on ? "bg-primary-50" : "hover:bg-surface-mid",
              )}
            >
              <TickMark checked={r.on} />
              <span className="flex-1">{r.label}</span>
              {r.hint && <span className="text-xs font-medium text-ink-muted">{r.hint}</span>}
            </button>
          ))}
          <div className="mt-1 flex justify-end border-t border-border-subtle px-1 pb-0.5 pt-1.5">
            <button type="button" onClick={() => setOpen(false)} className="h-[30px] rounded-lg bg-on-surface px-3 text-xs font-bold text-white">
              Done
            </button>
          </div>
        </div>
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
}: {
  draft: FollowUpDraft;
  groups: CustomerGroup[];
  saving: boolean;
  onChange: (patch: Partial<FollowUpDraft>) => void;
  onCancel: () => void;
  onSave: () => void;
  extra?: ReactNode;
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
    { key: "every", label: "Every source", hint: "no limit", on: every, pick: () => onChange({ sources: [] }) },
    ...SOURCES.map((s) => ({
      key: s.key,
      label: s.label,
      hint: s.hint,
      on: draft.sources.includes(s.key),
      pick: () => {
        const next = toggle(draft.sources, s.key);
        onChange({ sources: SOURCES.map((x) => x.key).filter((k) => next.includes(k)) });
      },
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
      <MultiPick title="Lead sources" summary={sourceSummary(draft.sources)} rows={srcRows} />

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
