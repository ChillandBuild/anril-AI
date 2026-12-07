/** One skeleton for the whole Brain page, so nothing pops in and pushes the rest down. */
export function BrainSkeleton() {
  return (
    <div className="flex w-full min-w-0 flex-col gap-4" role="status" aria-label="Loading Anril Brain">
      <div className="flex items-center justify-between gap-3">
        <div className="h-10 w-56 animate-pulse rounded-xl bg-surface-mid" />
        <div className="h-9 w-40 animate-pulse rounded-xl bg-surface-mid" />
      </div>
      <div className="h-11 animate-pulse rounded-xl bg-surface-mid" />
      <div className="flex gap-2 border-b border-border-subtle pb-2">
        {[0, 1, 2, 3, 4].map((i) => (
          <div key={i} className="h-8 w-24 animate-pulse rounded-lg bg-surface-mid" />
        ))}
      </div>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {[0, 1, 2, 3].map((i) => (
          <div key={i} className="h-20 animate-pulse rounded-xl bg-surface-mid" />
        ))}
      </div>
      <div className="h-28 animate-pulse rounded-2xl bg-surface-mid" />
      <div className="h-40 animate-pulse rounded-2xl bg-surface-mid" />
    </div>
  );
}
