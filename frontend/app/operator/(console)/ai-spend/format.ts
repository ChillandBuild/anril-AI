/** Shared by the AI Spend page, its rates panel and a client's Token Consumption tab. */

export const PROVIDER_LABELS: Record<string, string> = {
  groq: "Groq",
  gemini: "Google",
  openai: "OpenAI",
  sarvam: "Sarvam",
  jina: "Jina",
};

/** usage_date is an India (IST) business day, so date pickers count IST days too. */
export function isoDaysAgo(days: number): string {
  const ist = new Date(Date.now() + 5.5 * 3600_000 - days * 86_400_000);
  return ist.toISOString().slice(0, 10);
}

export function fmt(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`;
  return n.toLocaleString("en-IN");
}

export function fmtCost(n: number): string {
  if (n > 0 && n < 10) return `₹${n.toFixed(2)}`;   // embeddings cost paise; never show ₹0 for real spend
  if (n >= 100_000) return `₹${(n / 100_000).toFixed(2)}L`;
  return `₹${n.toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;
}
