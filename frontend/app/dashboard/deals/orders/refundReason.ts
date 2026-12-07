/** The reason a cancel or refund is saved with: the picked chip, or the typed text when the chip is
 *  "Other". The error says which of the two is missing. */
export function refundReason(picked: string, typed: string): { why: string; error: string | null } {
  if (!picked) return { why: "", error: "Pick why" };
  const why = picked === "Other" ? typed.trim() : picked;
  if (!why) return { why: "", error: "You picked Other: type the reason in the box" };
  return { why, error: null };
}
