/**
 * "Turned hot: 40% of first chats": each later step as a share of the FIRST step.
 * Not step-to-step, because Paid counts every new chat who paid (hot or not) and could pass 100%.
 */
export function stepRates(steps: { label: string; count: number }[]): { label: string; pct: number | null }[] {
  if (steps.length < 2) return [];
  const first = steps[0];
  return steps.slice(1).map((s) => ({
    label: s.label,
    pct: first.count > 0 ? Math.round((s.count / first.count) * 100) : null,
  }));
}

/** Text for one funnel rate, e.g. "Paid: 8% of first chats". */
export function stepRateText(r: { label: string; pct: number | null }, firstLabel: string): string {
  return `${r.label}: ${r.pct === null ? "—" : `${r.pct}%`} of ${firstLabel.toLowerCase()}s`;
}
