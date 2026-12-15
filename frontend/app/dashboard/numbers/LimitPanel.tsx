"use client";

import { useState } from "react";
import { Clock, Info, RefreshCw, TrendingUp } from "lucide-react";
import { cn } from "@/lib/utils";
import { META_LEVELS, UNLIMITED_TIER, type Hourly } from "./types";

const HOURS = 24;
const EMPTY = Array<number>(HOURS).fill(0);

type FocusNumber = { id: string; display_name: string };

/** The next level and how Meta grants it (the same ladder the limits guide shows). */
export function nextLevel(limit: number): { name: string; how: string } | null {
  const next = META_LEVELS.find((l) => l.limit > limit);
  if (!next) return null;
  return {
    name: next.limit >= UNLIMITED_TIER ? "no daily limit" : `${next.limit.toLocaleString()} a day`,
    how: next.reach === "verify" ? "verify your business" : `use half your limit (${Math.ceil(limit / 2).toLocaleString()}) in 7 days`,
  };
}

/** "Next to free up": the oldest hour that still has people in it. Slot i frees within i + 1 hours. */
export function freeUp(bars: number[]): string | null {
  const i = bars.findIndex((v) => v > 0);
  if (i < 0) return null;
  const who = `${bars[i].toLocaleString()} ${bars[i] === 1 ? "person" : "people"}`;
  return i === 0 ? `${who} within the hour` : `${who} within ${i + 1} h`;
}

function barLabel(v: number, slot: number): string {
  const ago = HOURS - 1 - slot;
  const when = ago === 0 ? "in the last hour" : `${ago} h ago`;
  return `${v.toLocaleString()} ${v === 1 ? "person" : "people"}, last sent ${when}`;
}

function Gauge({ pct }: { pct: number }) {
  // A half circle: 180 degrees of a radius-80 arc.
  const len = Math.PI * 80;
  return (
    <svg viewBox="0 0 200 110" className="w-full max-w-[230px]" aria-hidden="true">
      <path d="M20 100 A80 80 0 0 1 180 100" fill="none" stroke="rgba(255,255,255,.12)" strokeWidth="16" strokeLinecap="round" />
      <path
        d="M20 100 A80 80 0 0 1 180 100"
        fill="none"
        stroke="#3fbcbf"
        strokeWidth="16"
        strokeLinecap="round"
        strokeDasharray={`${(Math.max(pct, 1) / 100) * len} ${len}`}
      />
    </svg>
  );
}

/** Meta's one daily limit, shared by every number: the gauge, and who counts toward it hour by hour. */
export function LimitPanel({
  sent,
  limit,
  hourly,
  numbers,
  canSync,
  syncing,
  onSync,
  onShowGuide,
}: {
  sent: number;
  limit: number | null;
  hourly: Hourly | null;
  numbers: FocusNumber[];
  canSync: boolean;
  syncing: boolean;
  onSync: () => void;
  onShowGuide: () => void;
}) {
  const [focus, setFocus] = useState<string>("all");
  const unlimited = limit !== null && limit >= UNLIMITED_TIER;
  const hasLimit = limit !== null && limit > 0 && !unlimited;
  const cap = hasLimit ? limit : 0;
  const pct = hasLimit ? Math.min((sent / cap) * 100, 100) : 0;
  const pctText = pct > 0 && pct < 1 ? "<1%" : `${Math.round(pct)}%`;
  const left = Math.max(cap - sent, 0);
  const next = hasLimit ? nextLevel(cap) : null;

  const focusId = numbers.some((n) => n.id === focus) ? focus : "all";
  const bars = focusId === "all" ? hourly?.total ?? EMPTY : hourly?.per_number[focusId] ?? EMPTY;
  const peak = Math.max(...bars, 1);
  const free = freeUp(bars);
  // The hourly split can be missing (not deployed yet, or it failed): never claim nobody was counted then.
  const hourlyMissing = sent > 0 && (hourly?.total ?? EMPTY).every((v) => v === 0);
  const tabs = [{ id: "all", display_name: "All" }, ...numbers];

  const headline = unlimited ? "No daily limit" : !hasLimit ? "Limit not synced yet" : null;

  return (
    <section
      aria-label="Meta's daily limit over the last 24 hours"
      className="rounded-2xl bg-navy p-4 text-white shadow-card md:rounded-card md:p-7"
    >
      <div className="flex flex-col gap-5 lg:flex-row lg:items-stretch lg:gap-8">
        {/* Gauge (desktop) / big number (phone) */}
        <div className="flex shrink-0 flex-col gap-1 lg:w-[260px] lg:items-center lg:justify-center lg:text-center">
          <span className="font-label text-xs font-semibold text-white/65 md:hidden">Today&apos;s limit, shared by every number</span>
          {headline ? (
            <div className="flex flex-col gap-2 lg:items-center">
              <span className="font-display text-2xl font-bold">{headline}</span>
              <span className="font-body text-xs text-white/65">
                {sent.toLocaleString()} {sent === 1 ? "person" : "people"} counted in the last 24 h
              </span>
              {!unlimited && canSync && (
                <button
                  onClick={onSync}
                  disabled={syncing}
                  className="mt-1 inline-flex h-9 w-fit items-center gap-2 rounded-xl bg-white/10 px-3.5 font-label text-xs font-bold text-white transition-colors hover:bg-white/20 disabled:opacity-50"
                >
                  <RefreshCw size={13} className={syncing ? "animate-spin" : ""} />
                  {syncing ? "Syncing…" : "Sync from Meta"}
                </button>
              )}
            </div>
          ) : (
            <>
              <div className="relative hidden w-full justify-center lg:flex">
                <Gauge pct={pct} />
                <div className="absolute inset-x-0 bottom-0 flex flex-col items-center">
                  <span className="font-mono text-4xl font-bold tracking-tight">{sent.toLocaleString()}</span>
                  <span className="font-body text-xs text-white/65">
                    of {cap.toLocaleString()} people · {pctText}
                  </span>
                </div>
              </div>
              <div className="flex items-end justify-between gap-3 lg:hidden">
                <div className="flex items-baseline gap-1.5">
                  <span className="font-mono text-3xl font-bold tracking-tight">{sent.toLocaleString()}</span>
                  <span className="font-mono text-sm text-white/65">/ {cap.toLocaleString()}</span>
                </div>
                <span className="rounded-full bg-navy-accent/15 px-2.5 py-1 font-label text-xs font-bold text-navy-accent">
                  {pctText} used
                </span>
              </div>
              <span className="hidden font-body text-xs text-white/80 lg:mt-2 lg:block">
                {left.toLocaleString()} left · shared by every number
              </span>
            </>
          )}
        </div>

        {/* Who counts, hour by hour */}
        <div className="flex min-w-0 flex-1 flex-col gap-3">
          <div className="hidden flex-wrap items-start justify-between gap-3 md:flex">
            <div>
              <h2 className="font-display text-lg font-bold">Who counts toward today&apos;s limit</h2>
              <p className="font-body text-xs text-white/65">
                Each person stays counted for 24 hours after their last template, then drops off.
              </p>
            </div>
            {numbers.length > 1 && (
              <div role="group" aria-label="Show people counted by" className="flex flex-wrap gap-1 rounded-xl bg-white/[.07] p-1">
                {tabs.map((t) => (
                  <button
                    key={t.id}
                    onClick={() => setFocus(t.id)}
                    aria-pressed={focusId === t.id}
                    className={cn(
                      "h-8 max-w-[160px] truncate rounded-lg px-3 font-label text-xs font-bold transition-colors",
                      focusId === t.id ? "bg-white text-navy" : "text-white/75 hover:text-white"
                    )}
                  >
                    {t.display_name}
                  </button>
                ))}
              </div>
            )}
          </div>

          <div
            role="img"
            aria-label={`When the ${sent.toLocaleString()} people counted were last sent a template, over the last 24 hours`}
            className="flex h-14 items-end gap-[3px] border-b border-white/15 md:h-32 md:gap-1"
          >
            {bars.map((v, i) => (
              <div
                key={i}
                title={barLabel(v, i)}
                className="min-h-[2px] flex-1 rounded-t-[3px] bg-navy-accent"
                style={{ height: `${(v / peak) * 100}%` }}
              />
            ))}
          </div>
          <div className="flex justify-between font-mono text-[10px] text-white/60">
            <span>24 h ago</span>
            <span className="hidden md:inline">18 h</span>
            <span>12 h</span>
            <span className="hidden md:inline">6 h</span>
            <span className="text-navy-accent">now</span>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <span className="inline-flex items-center gap-1.5 font-body text-xs text-white/80 md:rounded-full md:bg-navy-accent/15 md:px-3 md:py-1.5 md:text-[#bdeeee]">
              <Clock size={13} className="hidden md:block" aria-hidden="true" />
              {hourlyMissing ? "Hour-by-hour view isn't available right now" : free ? `Next to free up: ${free}` : focusId === "all" ? "Nobody counted in the last 24 hours" : "Nobody counted from this number in the last 24 hours"}
              {hasLimit && <span className="md:hidden">&nbsp;· {left.toLocaleString()} left</span>}
            </span>
            {next && (
              <span className="hidden items-center gap-1.5 rounded-full bg-white/[.07] px-3 py-1.5 font-body text-xs text-white/80 md:inline-flex">
                <TrendingUp size={13} aria-hidden="true" />
                Next level, {next.name}: {next.how}
              </span>
            )}
            <button
              onClick={onShowGuide}
              className="hidden items-center gap-1 font-label text-xs font-bold text-white/75 underline-offset-2 hover:text-white hover:underline md:inline-flex"
            >
              <Info size={13} aria-hidden="true" />
              How limits work
            </button>
          </div>
        </div>
      </div>
    </section>
  );
}
