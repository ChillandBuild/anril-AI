/** Same rule as POST /leads/<id>/takeover (backend/app/routes/leads.py), so the button never offers a claim
 *  the server refuses:
 *  - someone else's call-back: claimable 15 minutes past its time (the owner gets first chance);
 *  - a call-back with no owner (a Bulk Calls press of 1 nobody was given): claimable as soon as it is due,
 *    never before, because a claim moves the call-back to "now". */
export const OWNER_FIRST_CHANCE_MS = 15 * 60 * 1000;

export function canClaim(
  cb: { assignedTo: string | null | undefined; scheduledFor: string; callerId: string | null | undefined },
  now: Date = new Date(),
): boolean {
  if (!cb.callerId) return false;
  if (cb.assignedTo === cb.callerId) return false;
  const due = new Date(cb.scheduledFor).getTime();
  return now.getTime() >= (cb.assignedTo ? due + OWNER_FIRST_CHANCE_MS : due);
}
