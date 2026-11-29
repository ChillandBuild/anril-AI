/** The short "what they want · budget" line shown in the phone chat header only. */
export function wantsBudgetLine(collected: Record<string, unknown> | null | undefined): string {
  const pick = (k: string) => {
    const v = collected?.[k];
    return typeof v === "string" || typeof v === "number" ? String(v).trim() : "";
  };
  return [pick("wants"), pick("budget")].filter(Boolean).join(" · ");
}
