"use client";

import { Building2 } from "lucide-react";
import { BusinessLineSelect, businessLineLabel } from "@/components/BusinessLineSelect";
import type { BusinessLine } from "@/lib/businessLinesApi";
import { cn } from "@/lib/utils";

/** Which business a Knowledge file belongs to: a badge, plus a "Business" select for people who can edit.
 *  Renders nothing unless "Businesses on this number" is on (the caller passes `shown`). */
export default function DocBusiness({
  businessLineId,
  lines,
  shown,
  canEdit,
  busy,
  onChange,
  className,
}: {
  businessLineId: string | null | undefined;
  lines: BusinessLine[];
  shown: boolean;
  canEdit: boolean;
  busy?: boolean;
  onChange: (id: string | null) => void;
  className?: string;
}) {
  if (!shown) return null;
  const label = businessLineLabel(businessLineId, lines);
  const shared = label === "Shared";
  return (
    <div className={cn("flex flex-wrap items-center gap-1.5", className)}>
      <span
        className={cn(
          "inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-semibold border",
          shared
            ? "bg-surface-low text-on-surface-muted border-surface-mid"
            : "bg-primary-50 text-primary-700 border-primary-100",
        )}
        data-testid="doc-business-badge"
      >
        <Building2 size={11} /> {label}
      </span>
      {canEdit && (
        <BusinessLineSelect
          value={businessLineId ?? null}
          onChange={onChange}
          lines={lines}
          enabled={shown}
          disabled={busy}
          aria-label="Business for this file"
        />
      )}
    </div>
  );
}
