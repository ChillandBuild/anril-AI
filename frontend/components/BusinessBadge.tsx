import { businessLineLabel } from "@/components/BusinessLineSelect";
import type { BusinessLine } from "@/lib/businessLinesApi";

/** The save body with the business label added, but only when the select is on screen.
 *  Single-business clients (and a backend without migration 369) never see the key at all. */
export function withBusinessLine<T extends object>(
  body: T,
  shown: boolean,
  value: string | null,
): T & { business_line_id?: string | null } {
  return shown ? { ...body, business_line_id: value } : body;
}

/** Small pill on a row: which business this belongs to. Renders nothing when the feature is off. */
export function BusinessBadge({
  id,
  lines,
  shown,
  className,
}: {
  id: string | null | undefined;
  lines: BusinessLine[];
  shown: boolean;
  className?: string;
}) {
  if (!shown) return null;
  return (
    <span
      className={
        className ??
        "inline-flex max-w-[10rem] items-center truncate rounded-full bg-primary/10 px-2 py-0.5 font-label text-xs font-bold text-primary"
      }
      title="Business"
    >
      {businessLineLabel(id, lines)}
    </span>
  );
}
