/** "37 new leads this week · up 16% on last week": the period, what is counted, and the change in one line. */
export function growthLabel(count: number, pct: number | null | undefined, period: "7d" | "30d"): string {
  const plural = count === 1 ? "" : "s";
  const head = period === "7d" ? `${count} new lead${plural} this week` : `${count} new chat${plural}, last 30 days`;
  if (pct == null || pct === 0) return head;
  const against = period === "7d" ? "last week" : "the 30 before";
  return `${head} · ${pct > 0 ? "up" : "down"} ${Math.abs(pct)}% on ${against}`;
}
