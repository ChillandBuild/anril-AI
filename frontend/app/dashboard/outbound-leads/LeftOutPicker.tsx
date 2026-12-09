"use client";
import { useMemo, useState } from "react";
import { Search } from "lucide-react";
import { TickMark } from "@/components/ui/controls";
import { cn, formatPhone } from "@/lib/utils";
import {
  matchPeople, reasonChips, REASON_LABEL, tabsFor, toggleAll, weekRangeLabel,
  type LeftOutPerson, type LeftOutReason,
} from "./leftOut";

const MAX_ROWS = 200;

const CHIP: Record<LeftOutReason, string> = {
  said_stop: "bg-slate-100 text-slate-700",
  said_no: "bg-rose-50 text-rose-700",
  no_reply: "bg-amber-50 text-amber-800",
  weekly_limit: "bg-sky-50 text-sky-700",
};

const AVATAR = [
  "bg-teal-100 text-teal-800", "bg-indigo-100 text-indigo-800", "bg-orange-100 text-orange-800",
  "bg-emerald-100 text-emerald-800", "bg-fuchsia-100 text-fuchsia-800",
];

function initials(name: string | null): string {
  if (!name?.trim()) return "#";
  return name.trim().split(/\s+/).map((w) => w[0]).slice(0, 2).join("").toUpperCase();
}

type Props = {
  people: LeftOutPerson[];
  weeklyLimit: number;
  weekStart: string;
  weekEnd: string;
  picked: Set<string>;
  onChange: (next: Set<string>) => void;
};

// Everyone a send would skip but who can still be reached, listed once each. Skipped unless ticked.
// A tick is per person, so someone under two tabs is ticked in both.
export function LeftOutPicker({ people, weeklyLimit, weekStart, weekEnd, picked, onChange }: Props) {
  const [tab, setTab] = useState<"all" | LeftOutReason>("all");
  const [query, setQuery] = useState("");

  const tabs = useMemo(() => tabsFor(people), [people]);
  const activeTab = tabs.some((t) => t.key === tab) ? tab : "all";
  const inTab = useMemo(
    () => (activeTab === "all" ? people : people.filter((p) => p.reasons[activeTab] !== undefined)),
    [people, activeTab],
  );
  const shown = useMemo(() => matchPeople(inTab, query), [inTab, query]);
  const drawn = shown.length > MAX_ROWS ? shown.slice(0, MAX_ROWS) : shown;
  const pickedInShown = useMemo(() => shown.reduce((n, p) => n + (picked.has(p.phone) ? 1 : 0), 0), [shown, picked]);
  const allPicked = shown.length > 0 && pickedInShown === shown.length;
  const somePicked = pickedInShown > 0 && !allPicked;

  if (people.length === 0) return null;
  const n = people.length;

  function toggleOne(phone: string) {
    const next = new Set(picked);
    if (next.has(phone)) next.delete(phone);
    else next.add(phone);
    onChange(next);
  }

  return (
    <section className="rounded-2xl border border-surface-mid bg-white shadow-[0_1px_2px_rgba(10,21,40,.04)]">
      <div className="flex flex-wrap items-end justify-between gap-3 px-4 pt-4 sm:px-5">
        <div className="min-w-0">
          <h3 className="font-display text-base font-bold text-on-surface">Left out of this send</h3>
          <p className="mt-0.5 font-body text-sm text-on-surface-muted">
            {n.toLocaleString()} {n === 1 ? "person" : "people"}, each listed once. Tick anyone to send to them anyway.
          </p>
        </div>
        <span
          className={cn(
            "shrink-0 rounded-full px-2.5 py-1 font-label text-xs font-semibold tabular-nums",
            picked.size ? "bg-primary/10 text-primary" : "bg-surface-low text-on-surface-muted",
          )}
        >
          {picked.size.toLocaleString()} picked
        </span>
        <div className="relative w-full">
          <Search size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-on-surface-muted" />
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search name or number"
            aria-label="Search people left out"
            className="h-10 w-full rounded-xl border border-surface-mid bg-white pl-9 pr-3 font-body text-base sm:text-sm text-on-surface placeholder:text-on-surface-muted focus:outline-none focus:ring-2 focus:ring-primary/25"
          />
        </div>
      </div>

      <div role="tablist" aria-label="Why they are left out" className="mt-3 flex gap-1 overflow-x-auto border-b border-surface-mid px-2 sm:px-3">
        {tabs.map((t) => {
          const on = t.key === activeTab;
          return (
            <button
              key={t.key}
              type="button"
              role="tab"
              aria-selected={on}
              onClick={() => setTab(t.key)}
              className={cn(
                "relative shrink-0 px-3 py-2.5 font-label text-sm font-semibold transition-colors",
                on ? "text-on-surface" : "text-on-surface-muted hover:text-on-surface",
              )}
            >
              {t.label}
              <span
                className={cn(
                  "ml-1.5 rounded-md px-1.5 py-0.5 text-[11px] tabular-nums",
                  on ? "bg-on-surface text-white" : "bg-surface-low text-on-surface-muted",
                )}
              >
                {t.count.toLocaleString()}
              </span>
              {on && <span className="absolute inset-x-2 -bottom-px h-0.5 rounded-full bg-primary" />}
            </button>
          );
        })}
      </div>

      <div className="flex items-center justify-between gap-2 border-b border-surface-mid bg-surface-low/60 px-4 py-2">
        <button
          type="button"
          role="checkbox"
          aria-checked={allPicked ? true : somePicked ? "mixed" : false}
          disabled={shown.length === 0}
          onClick={() => onChange(toggleAll(picked, shown, !allPicked))}
          className="flex min-w-0 select-none items-center gap-2.5 py-1 text-left disabled:opacity-40"
        >
          <TickMark checked={allPicked} indeterminate={somePicked} size="sm" />
          <span className="truncate font-body text-sm font-semibold text-on-surface">
            {activeTab === "all" ? "Select all" : `Select all ${REASON_LABEL[activeTab].toLowerCase()}`}
            <span className="font-normal text-on-surface-muted"> · {pickedInShown.toLocaleString()} of {shown.length.toLocaleString()} picked</span>
          </span>
        </button>
        {picked.size > 0 && (
          <button type="button" onClick={() => onChange(new Set())} className="shrink-0 font-label text-xs font-semibold text-primary hover:underline">
            Clear {picked.size.toLocaleString()}
          </button>
        )}
      </div>

      <div role="group" aria-label="People left out" className="divide-y divide-surface-mid sm:max-h-[420px] sm:overflow-y-auto">
        {drawn.length === 0 ? (
          <p className="px-5 py-6 font-body text-sm text-on-surface-muted">No one matches that search.</p>
        ) : (
          drawn.map((p) => {
            const on = picked.has(p.phone);
            return (
              <button
                key={p.phone}
                type="button"
                role="checkbox"
                aria-checked={on}
                onClick={() => toggleOne(p.phone)}
                className={cn(
                  "flex w-full select-none items-center gap-3 px-4 py-3 text-left transition-colors",
                  on ? "bg-primary/[0.06]" : "hover:bg-surface-low/70",
                )}
              >
                <TickMark checked={on} size="sm" />
                <span
                  aria-hidden="true"
                  className={cn(
                    "grid h-8 w-8 shrink-0 place-items-center rounded-full font-label text-[11px] font-bold",
                    AVATAR[(p.phone.charCodeAt(p.phone.length - 1) || 0) % AVATAR.length],
                  )}
                >
                  {initials(p.name)}
                </span>
                <span className="min-w-0 flex-1 sm:flex sm:items-center sm:gap-4">
                  <span className="block shrink-0 sm:w-44">
                    <span className={cn("block truncate font-body text-sm font-semibold", p.name ? "text-on-surface" : "text-on-surface-muted")}>
                      {p.name || "No name"}
                    </span>
                    <span className="block font-body text-xs tabular-nums text-on-surface-muted">{formatPhone(`+${p.phone}`)}</span>
                  </span>
                  <span className="mt-1 flex flex-wrap gap-1 sm:mt-0">
                    {reasonChips(p.reasons).map((c) => (
                      <span
                        key={c.key}
                        title={c.key === "weekly_limit" ? `This week: ${weekRangeLabel(weekStart, weekEnd)}` : undefined}
                        className={cn("inline-flex items-center whitespace-nowrap rounded-md px-1.5 py-0.5 font-label text-[11px] font-semibold", CHIP[c.key])}
                      >
                        {c.text}
                      </span>
                    ))}
                  </span>
                </span>
              </button>
            );
          })
        )}
        {shown.length > MAX_ROWS && (
          <p className="px-5 py-2.5 font-body text-xs text-on-surface-muted">
            Showing {MAX_ROWS} of {shown.length.toLocaleString()}. Search to find others.
          </p>
        )}
      </div>

      <p className="rounded-b-2xl border-t border-surface-mid bg-surface-low/50 px-4 py-3 font-body text-xs text-on-surface-muted sm:px-5">
        A person under two tabs is the same row: ticking them in one ticks them in both, and they&apos;re counted once.
        {" "}Weekly limit is {weeklyLimit} {weeklyLimit === 1 ? "broadcast" : "broadcasts"} a person ({weekRangeLabel(weekStart, weekEnd)}).
      </p>
    </section>
  );
}
