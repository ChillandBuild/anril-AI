"use client";

import { useEffect, useState } from "react";
import { Select } from "@/components/ui/Select";
import { businessLinesApi, type BusinessLine } from "@/lib/businessLinesApi";
import { cachedRead, resetBusinessLines, storeRead } from "@/lib/businessLinesCache";

/** The label every surface shows for "no business picked". */
export const SHARED_LABEL = "Shared";

/** What a row labelled with an archived (or unknown) business shows. The AI hides such a row from
 *  every customer, so calling it "Shared" would be wrong, and saving it as Shared would expose it. */
export const ARCHIVED_LABEL = "Archived business (hidden)";

/** Name of the business with this id. null reads "Shared"; an id that is not one of the ACTIVE
 *  businesses (archived or unknown) reads "Archived business (hidden)". `lines` should be the ACTIVE businesses. */
export function businessLineLabel(id: string | null | undefined, lines: BusinessLine[]): string {
  if (!id) return SHARED_LABEL;
  const line = lines.find((l) => l.id === id && l.active !== false);
  return line ? line.name : ARCHIVED_LABEL;
}

/** The select's value and options. A current archived value stays selected as its own option, so the
 *  owner sees where the row really is and an untouched save keeps it (never silently Shared). */
export function businessLineOptions(
  value: string | null,
  lines: BusinessLine[],
): { value: string; options: { value: string; label: string }[] } {
  const archived = !!value && !lines.some((l) => l.id === value);
  return {
    value: value ?? "",
    options: [
      { value: "", label: "Shared (all businesses)" },
      ...(archived && value ? [{ value, label: ARCHIVED_LABEL }] : []),
      ...lines.map((l) => ({ value: l.id, label: l.name })),
    ],
  };
}

type LinesState = { lines: BusinessLine[]; enabled: boolean; loaded: boolean };
const OFF: LinesState = { lines: [], enabled: false, loaded: false };

function loadLines(): Promise<LinesState> {
  const fresh = cachedRead<LinesState>();
  if (fresh) return fresh;
  return storeRead(
    businessLinesApi
      .get()
      .then((s) => ({ lines: (s.lines || []).filter((l) => l.active), enabled: !!s.enabled, loaded: true }))
      .catch(() => {
        resetBusinessLines(); // try again next time; meanwhile the feature simply stays hidden
        return { ...OFF, loaded: true };
      }),
  );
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
  enabled,
  size = "sm",
  className,
  "aria-label": ariaLabel = "Business",
}: {
  value: string | null;
  onChange: (id: string | null) => void;
  lines: BusinessLine[];
  disabled?: boolean;
  /** The hook's `shown` (or `enabled`). Required, so no caller can forget the feature switch; false renders nothing. */
  enabled: boolean;
  size?: "sm" | "md";
  className?: string;
  "aria-label"?: string;
}) {
  if (!enabled || lines.length < 2) return null;
  const { value: current, options } = businessLineOptions(value, lines);
  return (
    <Select
      size={size}
      aria-label={ariaLabel}
      className={className ?? "w-auto"}
      value={current}
      onChange={(v) => onChange(v === "" ? null : v)}
      disabled={disabled}
      options={options}
    />
  );
}
