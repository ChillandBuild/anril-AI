export default function Loading() {
  return (
    <div role="status" className="mx-auto max-w-[1500px] animate-pulse space-y-4 px-4 py-6 lg:px-6">
      <span className="sr-only">Loading Memory Lab</span>
      <div className="h-8 w-64 rounded bg-surface-mid" />
      <div className="h-10 rounded bg-surface-mid" />
      <div className="grid gap-4 md:grid-cols-3">{[0, 1, 2].map((i) => <div key={i} className="h-40 rounded-card bg-surface-mid" />)}</div>
    </div>
  );
}
