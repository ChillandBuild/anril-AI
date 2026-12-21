"use client";

import { useState } from "react";
import { Card, Table } from "../parts";
import { busyLabel, TextField, type Question } from "../forms";

export interface FinalMonth {
  month: string;
  name: string;
  when: string;
  by: string;
}

type SetMonth = (form: { month: string; do: "final" | "reopen" }) => unknown;

/** The questions before "Mark as final" and "Open again": staff see a final month on WhatsApp. */
export function monthQuestion(month: string, name: string, setMonth: SetMonth, final: boolean): Question {
  return final
    ? { title: `Mark ${name} as final?`, confirm: "Mark as final", tone: "primary", run: () => setMonth({ month, do: "final" }),
        description: "This is for all offices. Staff can then see their salary for this month on WhatsApp (when Staff salary view is on in "
          + "Features). You can open it again later." }
    : { title: `Open ${name} again?`, confirm: "Open again", run: () => setMonth({ month, do: "reopen" }),
        description: "Staff stop seeing this month's salary on WhatsApp until it is marked final again. This is for all offices." };
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
/** "2026-11" → "Nov 2026", as the server writes it */
const monthName = (m: string) => `${MONTHS[Number(m.slice(5, 7)) - 1] ?? ""} ${m.slice(0, 4)}`;

/** Finalise any month that has ended, and the last final months with "Open again". */
export function FinalMonths({ months, lastMonth, busy, ask, setMonth }: {
  months: FinalMonth[];
  lastMonth: string;
  busy: string | null;
  ask: (q: Question) => void;
  setMonth: SetMonth;
}) {
  const [month, setPicked] = useState(lastMonth);
  return (
    <Card
      title="Final months"
      note={'Staff see a month\'s salary on WhatsApp (Menu → Salary details, when Staff salary view is on in Features) only after it is marked '
        + 'final here. Before that they see "not finalised yet", and this month so far as an estimate.'}
    >
      <form
        className="mb-4 flex flex-wrap items-end gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          if (month) ask(monthQuestion(month, monthName(month), setMonth, true));
        }}
      >
        <TextField label="Month to mark as final" type="month" value={month} max={lastMonth} required onChange={setPicked} />
        <button type="submit" className="btn-primary min-h-10" disabled={busy !== null}>
          {busyLabel(busy, `final-${month}`, "Mark as final", "Saving…")}
        </button>
      </form>
      {months.length ? (
        <Table head={["Month", "Final since", "By", ""]} minWidth={480}>
          {months.map((m) => (
            <tr key={m.month}>
              <td className="font-semibold text-ink">{m.name}</td>
              <td>{m.when}</td>
              <td>{m.by}</td>
              <td>
                <button type="button" className="btn-ghost min-h-10" disabled={busy !== null} aria-label={`Open ${m.name} again`}
                  onClick={() => ask(monthQuestion(m.month, m.name, setMonth, false))}>
                  {busyLabel(busy, `reopen-${m.month}`, "Open again", "Saving…")}
                </button>
              </td>
            </tr>
          ))}
        </Table>
      ) : <p className="text-sm text-ink-muted">No month is final yet.</p>}
    </Card>
  );
}
