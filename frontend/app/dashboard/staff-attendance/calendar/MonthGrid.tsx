import { ChevronLeft, ChevronRight, Flag } from "lucide-react";
import { cn } from "@/lib/utils";
import { Card } from "../parts";
import type { Cell, MonthGrid as Grid } from "./types";

const COLOUR: Record<string, string> = {
  present: "bg-green-100 text-green-900", late: "bg-amber-100 text-amber-900", absent: "bg-red-100 text-red-900", leave: "bg-blue-100 text-blue-900",
  off: "bg-slate-200 text-slate-800", holiday: "bg-violet-100 text-violet-900", offwork: "bg-primary-muted text-primary-dark",
  notyet: "bg-slate-50 text-ink-muted", flag: "bg-white ring-2 ring-inset ring-red-700",
};

/** One person's month. Every day shows its letter as well as its colour, and opens its details. */
export function MonthGrid({ grid, picked, onMonth, onDay }: {
  grid: Grid; picked: string | null; onMonth: (month: string) => void; onDay: (day: string) => void;
}) {
  return (
    <Card
      title={grid.title}
      right={
        <div className="flex gap-2">
          <button type="button" className="btn-ghost min-h-10" onClick={() => onMonth(grid.prev)}><ChevronLeft size={16} aria-hidden /> Previous</button>
          <button type="button" className="btn-ghost min-h-10 disabled:opacity-40" disabled={!grid.next} onClick={() => grid.next && onMonth(grid.next)}>
            Next <ChevronRight size={16} aria-hidden />
          </button>
        </div>
      }
    >
      <div className="grid grid-cols-7 gap-1 sm:gap-1.5">
        {grid.weekdays.map((name) => <div key={name} className="pb-1 text-center text-xs font-semibold text-ink-muted">{name}</div>)}
        {grid.cells.map((cell, i) => (
          <DayButton key={cell.day} cell={cell} column={i === 0 ? grid.lead + 1 : undefined} picked={cell.day === picked} onPick={() => onDay(cell.day)} />
        ))}
      </div>
      <ul aria-label="Colours" className="mt-4 flex flex-wrap gap-x-4 gap-y-2 text-xs text-ink-secondary">
        {grid.legend.map(({ kind, label }) => (
          <li key={kind} className="flex items-center gap-1.5"><span aria-hidden className={cn("h-3.5 w-3.5 rounded", COLOUR[kind])} />{label}</li>
        ))}
      </ul>
    </Card>
  );
}

function DayButton({ cell, column, picked, onPick }: { cell: Cell; column?: number; picked: boolean; onPick: () => void }) {
  const label = [cell.day, cell.title, cell.flag && "flagged"].filter(Boolean).join(", ");
  return (
    <button
      type="button"
      onClick={onPick}
      aria-label={label}
      aria-pressed={picked}
      title={cell.title || undefined}
      style={column ? { gridColumnStart: column } : undefined}
      className={cn("relative flex min-h-[3.25rem] flex-col items-center justify-center rounded-xl border border-transparent text-ink-muted hover:border-primary",
        cell.kind ? COLOUR[cell.kind] : "border-border-subtle", cell.flag && "ring-2 ring-inset ring-red-700",
        picked && "outline outline-[3px] outline-offset-1 outline-primary")}
    >
      <span className="text-sm font-bold">{cell.n}</span>
      <span className="text-[11px] font-semibold">{cell.code}</span>
      {cell.flag ? <Flag size={10} aria-hidden className="absolute right-1.5 top-1.5 text-red-700" /> : null}
    </button>
  );
}
