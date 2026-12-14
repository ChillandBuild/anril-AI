"use client";
import { Loader2 } from "lucide-react";
import type { UnsavedField } from "./setup";

/** Shown only while a typed box holds unsaved text. Switches and pickers save at once and never appear here. */
export function SaveBar({ fields, saving, onSave, onDiscard }: {
  fields: UnsavedField[];
  saving: boolean;
  onSave: () => void;
  onDiscard: () => void;
}) {
  if (fields.length === 0) return null;
  return (
    <div role="region" aria-label="Unsaved changes" className="sticky bottom-4 z-20 flex flex-wrap items-center justify-between gap-3 rounded-card border border-primary-muted bg-white px-4 py-3 shadow-lg">
      <p className="min-w-0 text-sm text-ink">
        <span className="font-semibold">Unsaved changes:</span>{" "}
        <span className="text-ink-secondary">{fields.map((f) => f.label).join(", ")}</span>
      </p>
      <div className="flex gap-2">
        <button
          type="button"
          onClick={onDiscard}
          disabled={saving}
          className="inline-flex h-10 items-center rounded-xl border border-border bg-white px-4 text-sm font-semibold text-ink transition-colors hover:bg-surface-low disabled:opacity-60"
        >
          Discard
        </button>
        <button
          type="button"
          onClick={onSave}
          disabled={saving}
          className="inline-flex h-10 min-w-[72px] items-center justify-center rounded-xl bg-primary px-4 text-sm font-semibold text-white transition-colors hover:bg-primary/90 disabled:opacity-60"
        >
          {saving ? <Loader2 size={16} className="animate-spin" /> : "Save"}
        </button>
      </div>
    </div>
  );
}
