"use client";
import Link from "next/link";
import { PRESETS } from "./journeysLogic";

/** Ready-made journeys: "Use this" opens the editor with one filled in (saved off). */
export function ReadyMade({ canManage }: { canManage: boolean }) {
  return (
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
  );
}
