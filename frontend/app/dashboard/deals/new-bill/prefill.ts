/** New bill "Handled by" suggestion (P72): the person who chatted with this customer.
 * Only a suggestion: staff's own pick always wins, and an id no longer on the team is never used. */
export function prefillSoldBy(current: string, handledBy: string | null | undefined, teamIds: string[]): string {
  if (current) return current;
  return handledBy && teamIds.includes(handledBy) ? handledBy : "";
}
