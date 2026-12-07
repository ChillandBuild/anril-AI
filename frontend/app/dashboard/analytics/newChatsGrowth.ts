import { growthLabel } from "../home/growthLabel";

/** The New chats tile may say "last 30 days ... on the 30 before" only when that is exactly what it compares. */
export function newChatsGrowth(
  preset: string, compareMode: string, value: number | null | undefined, before: number | null | undefined, hasBefore: boolean,
): { text: string; tone: "good" | "bad" | null } | null {
  if (preset !== "last_30d" || compareMode !== "previous" || !hasBefore || typeof value !== "number") return null;
  const pct = before == null || before === 0 ? null : Math.round(((value - before) / Math.abs(before)) * 100);
  return { text: growthLabel(value, pct, "30d"), tone: pct == null || pct === 0 ? null : pct > 0 ? "good" : "bad" };
}
