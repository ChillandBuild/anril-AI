import type { BrainHandover } from "./types";

export type HandoverFilter = "all" | "knowledge_gap" | "asked_for_human" | "other";

export const PAGE_SIZE = 10;

export const FILTER_LABELS: Record<HandoverFilter, string> = {
  all: "All",
  knowledge_gap: "Gaps in knowledge",
  asked_for_human: "Asked for a person",
  other: "Other",
};

export const FILTER_ORDER: HandoverFilter[] = ["all", "knowledge_gap", "asked_for_human", "other"];

/** Which chip a row belongs to: payment and "other" kinds both land under "other". */
function bucketOf(h: BrainHandover): Exclude<HandoverFilter, "all"> {
  if (h.kind === "knowledge_gap" || h.kind === "asked_for_human") return h.kind;
  return "other";
}

export function filterHandovers(items: BrainHandover[], f: HandoverFilter): BrainHandover[] {
  if (f === "all") return items;
  return items.filter((h) => bucketOf(h) === f);
}

export function filterCounts(items: BrainHandover[]): Record<HandoverFilter, number> {
  const counts: Record<HandoverFilter, number> = { all: items.length, knowledge_gap: 0, asked_for_human: 0, other: 0 };
  for (const h of items) counts[bucketOf(h)] += 1;
  return counts;
}

export function visibleItems(items: BrainHandover[], shown: number): { rows: BrainHandover[]; remaining: number } {
  const rows = items.slice(0, Math.max(0, shown));
  return { rows, remaining: items.length - rows.length };
}
