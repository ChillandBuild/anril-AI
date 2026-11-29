// "Only I can see cost price and profit" (P119). While the owner has it on, the API leaves every
// cost amount OUT for everyone else (the key is missing, never 0) and says `costs_hidden: true`;
// files that are only amounts answer 403 "Only the owner can see this." Pure helpers, unit-tested.

/** Said on a button or file the owner keeps to themselves (the backend's own words). */
export const OWNER_ONLY_TEXT = "Only the owner can see this.";
/** The calm line on a page whose amounts are blank for this login. */
export const COSTS_HIDDEN_NOTE = "Only the owner sees costs.";

/** A real amount in paise (a missing key, null or NaN is not one). */
export function isAmount(paise: unknown): paise is number {
  return typeof paise === "number" && Number.isFinite(paise);
}

/** The formatted amount, or "—" when the API left it out. */
export function amountOrDash(paise: unknown, format: (paise: number) => string): string {
  return isAmount(paise) ? format(paise) : "—";
}

/** A saved cost put back in a "Cost each" box: 48050 -> "480.5"; missing -> "" (never "NaN"). */
export function costTextOf(paise: unknown): string {
  return isAmount(paise) ? String(paise / 100) : "";
}

/** Did the API hide this answer's costs? Reads `costs_hidden` or `profit_hidden`. */
export function costsWereHidden(body: unknown): boolean {
  if (!body || typeof body !== "object") return false;
  const b = body as { costs_hidden?: unknown; profit_hidden?: unknown };
  return b.costs_hidden === true || b.profit_hidden === true;
}

/** The words for a failed download: a 403 says what the server said (or that only the owner can see it). */
export function downloadErrorText(status: number, detail: unknown, fallback: string): string {
  if (status === 403) return typeof detail === "string" && detail.trim() ? detail : OWNER_ONLY_TEXT;
  return fallback;
}
