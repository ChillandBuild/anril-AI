"use client";
import useSWR from "swr";
import { Notice, errorText } from "@/app/dashboard/bookings/bookingsUi";
import { journeysApi } from "@/lib/journeysApi";

function Tile({ label, n }: { label: string; n: number }) {
  return (
    <div className="rounded-xl border border-[#e2e8f0] bg-white px-3 py-2">
      <p className="text-xs font-bold text-ink-muted">{label}</p>
      <p className="text-xl font-bold tabular-nums text-ink">{n.toLocaleString("en-IN")}</p>
    </div>
  );
}

/** One journey's results. Test runs are left out. */
export function JourneyReport({ journeyId }: { journeyId: string }) {
  const { data, error } = useSWR(["journeys/report", journeyId], () => journeysApi.report(journeyId), { revalidateOnFocus: false });
  if (error) return <Notice tone="red">{errorText(error, "Could not load the report.")}</Notice>;
  if (!data) return <p className="text-sm text-ink-muted">Loading…</p>;
  if (data.started === 0) return <Notice>No customer has started this journey yet. Tests aren&apos;t counted.</Notice>;

  return (
    <div className="flex flex-col gap-4">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Tile label="Started" n={data.started} />
        <Tile label="In it now" n={data.running} />
        <Tile label="Finished" n={data.finished} />
        <Tile label="Stopped" n={data.stopped} />
      </div>

      <div className="overflow-x-auto rounded-xl border border-[#e2e8f0] bg-white">
        <table className="w-full min-w-[480px] text-left text-sm">
          <thead className="bg-[#f8fafc] text-xs font-bold text-ink-muted">
            <tr>
              <th className="px-3 py-2">Step</th>
              <th className="px-3 py-2">Sent</th>
              <th className="px-3 py-2">Sent as backup template</th>
              <th className="px-3 py-2">Skipped</th>
              <th className="px-3 py-2">Failed</th>
            </tr>
          </thead>
          <tbody>
            {data.steps.map((s) => (
              <tr key={s.index ?? "earlier"} className="border-t border-[#e2e8f0]">
                <td className="px-3 py-2 text-ink">{s.index === null ? s.what : `${s.index + 1}. ${s.what}`}</td>
                <td className="px-3 py-2 tabular-nums">{s.sent}</td>
                <td className="px-3 py-2 tabular-nums">{s.sent_fallback}</td>
                <td className="px-3 py-2 tabular-nums">{s.skipped}</td>
                <td className={`px-3 py-2 tabular-nums ${s.failed ? "font-bold text-rose-700" : ""}`}>{s.failed}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="grid gap-4 sm:grid-cols-2">
        <div>
          <h3 className="mb-1 text-xs font-bold text-ink-muted">Waiting right now, and why</h3>
          {data.held_now.length ? (
            <ul className="text-sm text-ink-secondary">
              {data.held_now.map((h) => <li key={h.code}>{h.n} · {h.words}</li>)}
            </ul>
          ) : <p className="text-sm text-ink-muted">No one is waiting.</p>}
        </div>
        <div>
          <h3 className="mb-1 text-xs font-bold text-ink-muted">Why people left early</h3>
          {data.stopped_why.length ? (
            <ul className="text-sm text-ink-secondary">
              {data.stopped_why.map((h) => <li key={h.code}>{h.n} · {h.words}</li>)}
            </ul>
          ) : <p className="text-sm text-ink-muted">No one has left early.</p>}
        </div>
      </div>
    </div>
  );
}
