// One page at a time may ask before the admin leaves it (Configuration, while typed text is unsaved).
// Menus that navigate by code call leaveWithGuard; plain links are caught by that page itself.

type Guard = (go: () => void) => void;

let guard: Guard | null = null;

export function setLeaveGuard(next: Guard | null) {
  guard = next;
}

export function leaveWithGuard(go: () => void) {
  if (guard) guard(go);
  else go();
}
