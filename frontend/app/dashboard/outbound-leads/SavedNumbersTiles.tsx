import { cn } from "@/lib/utils";

/** Step 3's "already saved?" check: not asked yet, being asked, failed, or how many of the different numbers
 *  are already customers (POST /upload/saved-numbers). */
export type SavedCheck = null | "checking" | "failed" | { saved: number };

/** "Already in Anril / New" for the different numbers across the lists. New is `different - saved`, so the two
 *  tiles always add up to the "N different numbers" line above them. Information only: it never blocks Next. */
export function SavedNumbersTiles({ check, different }: { check: SavedCheck; different: number }) {
  if (check === null) return null;
  if (check === "failed") {
    return (
      <p className="font-body text-xs text-on-surface-muted">
        Couldn&apos;t check which numbers are already saved. You can still go on.
      </p>
    );
  }
  const saved = check === "checking" ? null : Math.min(check.saved, different);
  return (
    <div className="grid max-w-md grid-cols-2 gap-3" aria-live="polite" aria-busy={saved === null}>
      <Tile label="Already in Anril" hint="Your customers" value={saved} />
      <Tile label="New" hint="Not saved yet" value={saved === null ? null : different - saved} accent />
    </div>
  );
}

function Tile({ label, hint, value, accent = false }: { label: string; hint: string; value: number | null; accent?: boolean }) {
  return (
    <div className="min-w-0 rounded-xl bg-white px-4 py-3 ring-1 ring-surface-mid">
      <p className="truncate font-label text-[11px] font-bold uppercase tracking-wider text-on-surface-muted">{label}</p>
      {value === null ? (
        <div className="mt-1.5 h-7 w-14 animate-pulse rounded-md bg-surface-mid" />
      ) : (
        <p className={cn("mt-1 font-display text-2xl font-bold tabular-nums", accent ? "text-primary" : "text-on-surface")}>
          {value.toLocaleString("en-IN")}
        </p>
      )}
      <p className="mt-0.5 truncate font-body text-xs text-on-surface-muted">{hint}</p>
    </div>
  );
}
