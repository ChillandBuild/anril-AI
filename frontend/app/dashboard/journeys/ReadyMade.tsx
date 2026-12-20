"use client";
import Link from "next/link";
import { COMING_LATER, PRESETS } from "./journeysLogic";

/** Ready-made journeys: the ones that work with today's starts (saved off), the rest shown as coming later. */
export function ReadyMade({ canManage }: { canManage: boolean }) {
  return (
    <div className="flex flex-col gap-4">
      <ul className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3" aria-label="Ready-made journeys">
        {PRESETS.map((p) => (
          <li key={p.key} className="flex flex-col gap-2 rounded-xl border border-[#e2e8f0] bg-white p-4">
            <h3 className="text-sm font-bold text-ink">{p.title}</h3>
            <p className="text-[13px] leading-snug text-ink-secondary">{p.summary}</p>
            {canManage ? (
              <Link href={`/dashboard/journeys/new?preset=${p.key}`} className="mt-auto self-start text-sm font-bold text-primary hover:underline">
                Use this ›
              </Link>
            ) : null}
          </li>
        ))}
      </ul>
      <div>
        <h3 className="mb-2 text-xs font-bold uppercase tracking-wide text-ink-muted">Coming later</h3>
        <ul className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {COMING_LATER.map((c) => (
            <li key={c.title} className="rounded-xl border border-dashed border-[#cbd5e1] bg-[#f8fafc] p-4">
              <p className="text-sm font-bold text-ink-secondary">{c.title}</p>
              <p className="text-[13px] leading-snug text-ink-muted">{c.summary}</p>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
