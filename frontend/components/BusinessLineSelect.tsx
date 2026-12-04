"use client";

import { useEffect, useState } from "react";
import { Select } from "@/components/ui/Select";
import { businessLinesApi, type BusinessLine } from "@/lib/businessLinesApi";

/** The label every surface shows for "no business picked". */
export const SHARED_LABEL = "Shared";

/** Name of the business with this id. null, unknown and archived ids all read "Shared":
 *  the AI treats a label it cannot resolve as Shared too. `lines` should be the ACTIVE businesses. */
export function businessLineLabel(id: string | null | undefined, lines: BusinessLine[]): string {
  if (!id) return SHARED_LABEL;
  const line = lines.find((l) => l.id === id && l.active !== false);
  return line ? line.name : SHARED_LABEL;
}

type LinesState = { lines: BusinessLine[]; enabled: boolean; loaded: boolean };
const OFF: LinesState = { lines: [], enabled: false, loaded: false };

// One read per page load, shared by every select and badge on the screen.
let cached: Promise<LinesState> | null = null;

function loadLines(): Promise<LinesState> {
  if (!cached) {
    cached = businessLinesApi
      .get()
      .then((s) => ({ lines: (s.lines || []).filter((l) => l.active), enabled: !!s.enabled, loaded: true }))
      .catch(() => {
        cached = null; // try again next time; meanwhile the feature simply stays hidden
        return { ...OFF, loaded: true };
      });
  }
  return cached;
}

/** Forget the cached read (call after the owner adds, renames or archives a business). */
export function resetBusinessLines(): void {
  cached = null;
}

/** The tenant's ACTIVE businesses and whether "Businesses on this number" is switched on.
 *  Until the read finishes (or if it fails) it reports off, so single-business clients see nothing new. */
export function useBusinessLines(): LinesState & { shown: boolean } {
  const [state, setState] = useState<LinesState>(OFF);
  useEffect(() => {
    let live = true;
    void loadLines().then((s) => {
      if (live) setState(s);
    });
    return () => {
      live = false;
    };
  }, []);
  // The label only appears when the feature is on AND there are at least 2 businesses to choose from.
  return { ...state, shown: state.enabled && state.lines.length >= 2 };
}

export function BusinessLineSelect({
  value,
  onChange,
  lines,
  disabled,
  enabled = true,
  size = "sm",
  className,
  "aria-label": ariaLabel = "Business",
}: {
  value: string | null;
  onChange: (id: string | null) => void;
  lines: BusinessLine[];
  disabled?: boolean;
  /** Pass the hook's `enabled`; false renders nothing. */
  enabled?: boolean;
  size?: "sm" | "md";
  className?: string;
  "aria-label"?: string;
}) {
  if (!enabled || lines.length < 2) return null;
  const known = value && lines.some((l) => l.id === value) ? value : "";
  return (
    <Select
      size={size}
      aria-label={ariaLabel}
      className={className ?? "w-auto"}
      value={known}
      onChange={(v) => onChange(v === "" ? null : v)}
      disabled={disabled}
      options={[
        { value: "", label: "Shared (all businesses)" },
        ...lines.map((l) => ({ value: l.id, label: l.name })),
      ]}
    />
  );
}
