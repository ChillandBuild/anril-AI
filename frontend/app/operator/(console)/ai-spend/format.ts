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

/** Always rupees and paise (₹1,00,100.20): embeddings cost paise, so rounding would show ₹0 for real spend. */
export function fmtCost(n: number): string {
  return `₹${n.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}
