import type { ReactNode } from "react";
import { cn } from "@/lib/utils";
import { Badge } from "../parts";
import { columns, type Numbers, type PersonTotals } from "../numbers";

interface PrintedDay {
  day: string;
  weekday: string;
  status: string;
  kind: string;
  in: string;
  out: string;
  hours: string;
  break: string;
  overtime: string;
  notes: string;
}

interface PrintedPerson extends Numbers {
  id: number;
  name: string;
  about: string;
  days: PrintedDay[];
}

/** What "person" answers (backend/app/staff_attendance/views.py). */
export interface Report {
  company: string;
  month: string;
  month_name: string;
  so_far: string;
  about: string;
  made: string;
  overtime: boolean;
  summary: { rows: PersonTotals[]; total: (Numbers & { people: number }) | null } | null;
  people: PrintedPerson[];
}

/** A table for paper: small, its heading again on every page, no row cut in two. text: how many of its first columns are words. */
function PaperTable({ head, text, children }: { head: string[]; text: number; children: ReactNode }) {
  return (
    <div className="overflow-x-auto print:overflow-visible">
      <table className={cn("w-full border-collapse text-left text-xs print:text-[8.5pt] print:leading-tight",
        "[&_td]:border-t [&_td]:border-border [&_td]:px-1.5 [&_td]:py-1 [&_th]:px-1.5 [&_th]:py-1 [&_tr]:break-inside-avoid")}>
        <thead className="table-header-group">
          <tr>{head.map((h, i) => <th key={h} scope="col" className={cn("align-bottom font-bold", i >= text && "text-right")}>{h}</th>)}</tr>
        </thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  );
}

const NoRows = ({ span, children }: { span: number; children: ReactNode }) => <tr><td colSpan={span} className="text-ink-muted">{children}</td></tr>;

export function Summary({ summary, overtime }: { summary: NonNullable<Report["summary"]>; overtime: boolean }) {
  const shown = columns(overtime);
  const { rows, total } = summary;
  const numbers = (of: Numbers) => shown.map((c) => <td key={c.key} className="text-right tabular-nums">{of[c.key]}</td>);
  return (
    <PaperTable head={["Person", "Office · team", ...shown.map((c) => c.label)]} text={2}>
      {rows.length ? rows.map((p) => (
        <tr key={p.id}><td><b>{p.name}</b>{p.left ? " (left)" : ""}</td><td>{p.where}</td>{numbers(p)}</tr>
      )) : <NoRows span={shown.length + 2}>Nobody in this month.</NoRows>}
      {total ? <tr className="font-bold [&>td]:border-t-2 [&>td]:border-ink"><td colSpan={2}>Total ({total.people} people)</td>{numbers(total)}</tr> : null}
    </PaperTable>
  );
}

export function PersonMonth({ person: p, overtime, newPage }: { person: PrintedPerson; overtime: boolean; newPage: boolean }) {
  const head = ["Date", "Day", "Status", "In", "Out", "Notes", "Hours", "Break (h)", ...(overtime ? ["Overtime (h)"] : [])];
  return (
    <section className={cn("mt-6", newPage && "print:mt-0 print:break-before-page")}>
      <h2 className="font-display text-lg font-bold">{p.name}</h2>
      <p className="text-xs text-ink-secondary">{p.about}</p>
      <dl className="my-3 grid grid-cols-2 gap-x-6 gap-y-1 text-xs sm:grid-cols-4 print:grid-cols-4">
        {columns(overtime).map((c) => (
          <div key={c.key} className="flex justify-between gap-2 border-b border-border py-1"><dt>{c.label}</dt><dd className="font-bold">{p[c.key]}</dd></div>
        ))}
      </dl>
      <PaperTable head={head} text={6}>
        {p.days.length ? p.days.map((d) => (
          <tr key={d.day}>
            <td className="whitespace-nowrap">{d.day}</td><td>{d.weekday}</td><td><Badge kind={d.kind}>{d.status}</Badge></td>
            <td className="whitespace-nowrap">{d.in}</td><td className="whitespace-nowrap">{d.out}</td><td>{d.notes}</td>
            <td className="text-right tabular-nums">{d.hours}</td><td className="text-right tabular-nums">{d.break}</td>
            {overtime ? <td className="text-right tabular-nums">{d.overtime}</td> : null}
          </tr>
        )) : <NoRows span={head.length}>No days in this month.</NoRows>}
      </PaperTable>
    </section>
  );
}
