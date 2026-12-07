export type ExpiryTone = "empty" | "expired" | "soon" | "ok";

/** How an expiry date (YYYY-MM-DD) looks today: past, inside the next 6 months, fine, or not filled in. */
export function expiryTone(expiry: string, today: Date): ExpiryTone {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(expiry)) return "empty";
  const [y, m, d] = expiry.split("-").map(Number);
  const exp = new Date(y, m - 1, d);
  const start = new Date(today.getFullYear(), today.getMonth(), today.getDate());
  if (exp < start) return "expired";
  const limit = new Date(start);
  limit.setMonth(limit.getMonth() + 6);
  return exp < limit ? "soon" : "ok";
}
