"use client";

import { useEffect, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { cn } from "@/lib/utils";
import { addDays, monthDays, rangeLabel, rangeOf, shiftMonth, shortDay } from "./dateRanges";

const WEEKDAYS = ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"];
const ARROW_DAYS: Record<string, number> = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 };
const MONTH_BUTTON =
  "flex h-9 w-9 items-center justify-center rounded-lg text-[#334155] transition-colors hover:bg-stone-100 disabled:cursor-default disabled:opacity-25 disabled:hover:bg-transparent";

function monthName(month: string) {
  return new Date(`${month}-01T00:00:00`).toLocaleDateString("en-GB", { month: "long", year: "numeric" });
}

/** One month at a time: tap the first day, then the last. Arrow keys move between days. */
export function RangeCalendar({
  from,
  to,
  max,
  onPick,
}: {
  from: string;
  to: string;
  /** The last day that can be picked. */
  max: string;
  onPick: (from: string, to: string) => void;
}) {
  const [month, setMonth] = useState(() => (to || max).slice(0, 7));
  /** The first tap; the next one completes the range. */
  const [start, setStart] = useState<string | null>(null);
  const [hovered, setHovered] = useState<string | null>(null);
  const [cursor, setCursor] = useState(to || max);
  const gridRef = useRef<HTMLDivElement>(null);
  const moveFocus = useRef(false);

  // After an arrow key, the day may be in a month that has only just been drawn.
  useEffect(() => {
    if (!moveFocus.current) return;
    moveFocus.current = false;
    gridRef.current?.querySelector<HTMLButtonElement>(`[data-day="${cursor}"]`)?.focus();
  }, [cursor]);

  const { lead, days } = monthDays(month);
  const shown = start ? rangeOf(start, hovered ?? start) : { from, to };
  // Exactly one day is reachable with Tab: the cursor, or the 1st when the cursor is in another month.
  const tabDay = days.includes(cursor) ? cursor : days[0];

  function tap(day: string) {
    setCursor(day);
    if (!start) {
      setStart(day);
      setHovered(null);
      return;
    }
    const range = rangeOf(start, day);
    onPick(range.from, range.to);
  }

  function handleKey(event: KeyboardEvent<HTMLButtonElement>, day: string) {
    const step = ARROW_DAYS[event.key];
    if (!step) return;
    event.preventDefault();
    const next = addDays(day, step);
    if (next > max) return;
    moveFocus.current = true;
    setMonth(next.slice(0, 7));
    setCursor(next);
    if (start) setHovered(next);
  }

  return (
    <div className="px-1 pb-1">
      <div className="mb-1 flex items-center justify-between font-label text-sm font-bold text-[#0A1528]">
        <button type="button" aria-label="Previous month" onClick={() => setMonth(shiftMonth(month, -1))} className={MONTH_BUTTON}>
          <ChevronLeft size={16} />
        </button>
        <span aria-live="polite">{monthName(month)}</span>
        <button type="button" aria-label="Next month" disabled={month >= max.slice(0, 7)} onClick={() => setMonth(shiftMonth(month, 1))} className={MONTH_BUTTON}>
          <ChevronRight size={16} />
        </button>
      </div>
      <div ref={gridRef} className="grid grid-cols-7 gap-y-0.5 text-center" onMouseLeave={() => setHovered(null)}>
        {WEEKDAYS.map((name) => (
          <span key={name} aria-hidden="true" className="py-1 font-label text-xs font-semibold text-[#64748b]">{name}</span>
        ))}
        {days.map((day, index) => {
          const isStart = day === shown.from;
          const isEnd = day === shown.to;
          const inside = day > shown.from && day < shown.to;
          return (
            <button
              key={day}
              type="button"
              data-day={day}
              disabled={day > max}
              tabIndex={day === tabDay ? 0 : -1}
              aria-label={shortDay(day)}
              aria-pressed={isStart || isEnd || inside}
              onClick={() => tap(day)}
              onMouseEnter={() => setHovered(day)}
              onKeyDown={(event) => handleKey(event, day)}
              style={index === 0 ? { gridColumnStart: lead + 1 } : undefined}
              className={cn(
                "h-9 font-label text-sm font-semibold tabular-nums text-[#0A1528] transition-none focus-visible:relative focus-visible:z-10 focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary-300",
                "disabled:cursor-default disabled:text-[#b6c0cc]",
                inside && "bg-primary-100",
                // Not bg-primary: globals.css animates and lifts every button with that class.
                (isStart || isEnd) && "bg-primary-800 text-white",
                isStart && "rounded-l-lg",
                isEnd && "rounded-r-lg",
                !isStart && !isEnd && !inside && "rounded-lg enabled:hover:bg-primary-50",
              )}
            >
              {Number(day.slice(8))}
            </button>
          );
        })}
      </div>
      <p aria-live="polite" className="pt-2 text-center font-body text-xs text-[#64748b]">
        {start
          ? <>From <b className="text-[#0A1528]">{shortDay(start, false)}</b>. Now tap the last day.</>
          : <b className="text-[#0A1528]">{rangeLabel(from, to)}</b>}
      </p>
    </div>
  );
}
