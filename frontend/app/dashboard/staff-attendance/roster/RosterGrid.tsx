"use client";

import { memo, useMemo } from "react";
import { Select, type SelectOption } from "@/components/ui/Select";
import { cn } from "@/lib/utils";
import { Table } from "../parts";

/* The week's grid: one row per person, one picker per day. Shapes as in backend roster.view. */

export interface RosterCell {
  day: string;
  /** "" = their usual plan, "off", or a shift id: what roster-save takes. */
  value: string;
  usual: string;
  plan: string;
}

export interface RosterPerson {
  id: number;
  name: string;
  phone: string;
  branch: string;
  team: string;
  cells: RosterCell[];
}

export interface RosterDay {
  day: string;
  label: string;
  holiday: string | null;
  off: number;
  set: number;
}

export interface RosterShift {
  id: number;
  name: string;
  label: string;
}

/** The form field of one cell, as roster.save reads it. */
export const cellKey = (staffId: number, day: string) => `c_${staffId}_${day}`;

export type Pick = (person: RosterPerson, cell: RosterCell, value: string) => void;

export function RosterGrid({ days, people, shifts, changes, canSet, disabled, onPick }: {
  days: RosterDay[];
  people: RosterPerson[];
  shifts: RosterShift[];
  changes: Record<string, string>;
  canSet: boolean;
  disabled: boolean;
  onPick: Pick;
}) {
  const shiftOptions = useMemo(() => shifts.map((s) => ({ value: String(s.id), label: s.name, text: s.name })), [shifts]);
  const head = ["Name", ...days.map((d) => (
    <span key={d.day} className="block">
      {d.label}
      {d.holiday ? <span className="block font-normal">Holiday: {d.holiday}</span> : null}
      <span className="block font-normal">{d.off} off</span>
    </span>
  ))];
  return (
    <Table head={head} minWidth={1080}>
      {people.map((p) => (
        <Row key={p.id} person={p} shiftOptions={shiftOptions} changes={changes} canSet={canSet} disabled={disabled} onPick={onPick} />
      ))}
    </Table>
  );
}

interface RowProps {
  person: RosterPerson;
  shiftOptions: SelectOption[];
  changes: Record<string, string>;
  canSet: boolean;
  disabled: boolean;
  onPick: Pick;
}

// Up to 25 rows x 7 pickers on a page: a change redraws only its own row.
const Row = memo(RowView, (a, b) =>
  a.person === b.person && a.shiftOptions === b.shiftOptions && a.canSet === b.canSet && a.disabled === b.disabled && a.onPick === b.onPick
  && a.person.cells.every((c) => a.changes[cellKey(a.person.id, c.day)] === b.changes[cellKey(b.person.id, c.day)]));

function RowView({ person, shiftOptions, changes, canSet, disabled, onPick }: RowProps) {
  const where = [person.branch, person.team].filter(Boolean).join(" · ");
  return (
    <tr>
      <th scope="row" className="sticky left-0 z-[1] min-w-36 bg-surface py-2.5 pr-4 text-left align-top font-semibold text-ink">
        {person.name}
        {where ? <span className="block text-xs font-normal text-ink-muted">{where}</span> : null}
      </th>
      {person.cells.map((c) => {
        const edited = changes[cellKey(person.id, c.day)];
        return (
          <td key={c.day} className="min-w-32">
            {canSet
              ? <CellPick person={person} cell={c} edited={edited} shiftOptions={shiftOptions} disabled={disabled} onPick={onPick} />
              : <span className={c.value ? "font-semibold text-ink" : "text-ink-muted"}>{c.plan}</span>}
          </td>
        );
      })}
    </tr>
  );
}

function CellPick({ person, cell, edited, shiftOptions, disabled, onPick }: {
  person: RosterPerson;
  cell: RosterCell;
  edited: string | undefined;
  shiftOptions: SelectOption[];
  disabled: boolean;
  onPick: Pick;
}) {
  const value = edited ?? cell.value;
  const options: SelectOption[] = [
    { value: "", label: `${cell.usual} (usual)`, text: cell.usual },
    ...shiftOptions,
    { value: "off", label: "Off" },
  ];
  // a shift removed since this cell was set
  if (cell.value && !options.some((o) => o.value === cell.value)) options.push({ value: cell.value, label: cell.plan });
  return (
    <>
      <Select
        aria-label={`${person.name}, ${cell.day}`}
        size="sm"
        className={cn("h-10", cell.value && "bg-primary-light/60 font-semibold",
          edited !== undefined && "border-amber-400 ring-2 ring-amber-200")}
        value={value}
        disabled={disabled}
        onChange={(v) => onPick(person, cell, v)}
        options={options}
      />
      {edited !== undefined ? <span className="mt-0.5 block text-xs font-semibold text-amber-700">Not saved</span> : null}
    </>
  );
}
