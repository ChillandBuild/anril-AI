/** One shared read of "Businesses on this number" per page load, kept short so a change made in
 *  Settings (or in another tab) shows up on the next screen. No imports: the API layer resets it
 *  after every successful change without a circular dependency. */
export const CACHE_MAX_AGE_MS = 60_000;

let entry: { promise: Promise<unknown>; at: number } | null = null;

/** The cached read, or null when there is none or it is older than CACHE_MAX_AGE_MS. */
export function cachedRead<T>(now: number = Date.now()): Promise<T> | null {
  if (!entry || now - entry.at > CACHE_MAX_AGE_MS) return null;
  return entry.promise as Promise<T>;
}

export function storeRead<T>(promise: Promise<T>, now: number = Date.now()): Promise<T> {
  entry = { promise, at: now };
  return promise;
}

/** Forget the cached read (after a settings change, or when the read failed). */
export function resetBusinessLines(): void {
  entry = null;
}
