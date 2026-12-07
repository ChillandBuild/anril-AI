/**
 * A tab opened before a new version went live still runs the old code. When it asks for a piece of that
 * old code, the server no longer has it and the page fails ("This page didn't load"); "Try again" re-uses
 * the same old code, so only a full reload helps. These helpers spot that case and reload once.
 */
export const RELOADED_KEY = "anril-reloaded-for-update";
const WINDOW_MS = 60_000;

const STALE = /ChunkLoadError|Loading (CSS )?chunk [\w-]+ failed|Failed to fetch dynamically imported module|Importing a module script failed|error loading dynamically imported module/i;

/** True for the errors a page gets when its code was replaced by an update. */
export function isStaleCodeError(error: unknown): boolean {
  if (!error || typeof error !== "object") return false;
  const e = error as { name?: unknown; message?: unknown };
  return STALE.test(`${String(e.name ?? "")} ${String(e.message ?? "")}`);
}

type Store = { getItem: (k: string) => string | null; setItem: (k: string, v: string) => void };

/** Reload the page to get the new version, at most once a minute (never a reload loop). True when it reloaded. */
export function reloadOnceForUpdate(store: Store, reload: () => void, now: number = Date.now()): boolean {
  try {
    const last = Number(store.getItem(RELOADED_KEY) || 0);
    if (now - last < WINDOW_MS) return false;
    store.setItem(RELOADED_KEY, String(now));
  } catch {
    return false;   // storage blocked: don't risk a loop, the button still reloads
  }
  reload();
  return true;
}
