// Window event that says "something Anril was waiting on was just fixed, dismissed
// or deleted". The badge store refreshes its count on it and the hub reloads (then
// re-checks again a few seconds later). The Knowledge page dispatches it after a
// file is deleted or added.

export const APPROVALS_CHANGED_EVENT = "approvals:changed";

export function announceApprovalsChanged(): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(new Event(APPROVALS_CHANGED_EVENT));
}
