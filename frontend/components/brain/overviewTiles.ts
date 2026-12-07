import type { ReportCard } from "@/lib/aiSetupApi";
import { formatRupees } from "@/components/deals/money";
import type { BrainOverviewData } from "./types";

export type OverviewTile = { key: string; value: string; label: string };

/** The "Last 7 days" row. Money shows only with permission and when the report carries it. */
export function overviewTiles(report: ReportCard | null, canSeeMoney: boolean): OverviewTile[] {
  if (!report) return [];
  const tiles: OverviewTile[] = [
    { key: "handled", value: report.handled_alone_pct == null ? "—" : `${Math.round(report.handled_alone_pct)}%`, label: "Chats handled alone" },
    { key: "passed", value: String(report.passed_to_person), label: "Passed to a person" },
    { key: "wrong", value: String(report.wrong_answers), label: "Answers marked wrong" },
  ];
  if (canSeeMoney && report.revenue_from_ai_paise != null) {
    tiles.push({ key: "money", value: formatRupees(report.revenue_from_ai_paise), label: "Money from AI chats" });
  }
  return tiles;
}

/** Each missing item as a link to the editor that fixes it. Older backends send labels only. */
export function missingLinks(data: Pick<BrainOverviewData, "missing" | "missing_items">): { label: string; href: string }[] {
  const items = data.missing_items ?? data.missing.map((label) => ({ label, tab: "description" as const }));
  return items.map((m) => ({ label: m.label, href: `/dashboard/knowledge?tab=${m.tab}` }));
}

// Every value knowledge_versions.reason may hold (migration 372 check constraint).
const CHANGE_LABELS: Record<string, string> = {
  baseline: "Starting version",
  edit: "Description edited",
  upload: "File uploaded",
  delete_document: "File removed",
  resort: "Items re-sorted",
  restore: "Earlier version restored",
  delete: "Item removed",
};

/** The stored machine word as plain words. */
export function changeLabel(reason: string | null): string {
  if (!reason) return "Description edited";
  const known = CHANGE_LABELS[reason];
  if (known) return known;
  const words = reason.replace(/_/g, " ").trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : "Description edited";
}
