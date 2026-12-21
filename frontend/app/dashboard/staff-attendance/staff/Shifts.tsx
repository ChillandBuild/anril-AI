"use client";

import Link from "next/link";
import { useState } from "react";
import { useAttendance } from "../context";
import { Badge, Card, Empty, Table } from "../parts";
import { ROOT } from "../tabs";
import { RowButton, useAsk } from "../forms";
import { ShiftDialog } from "./ShiftDialog";
import type { Changes } from "../context";
import type { Shift, StaffScreen } from "./types";

/** The company's shifts. People get one of them in "Edit"; anyone without one is on the default. */
export function Shifts({ data, act, busy }: Changes & { data: StaffScreen }) {
  const { can } = useAttendance();
  const [form, setForm] = useState<Shift | "new" | null>(null);
  const { ask, modal } = useAsk(busy !== null);
  const companyRule = data.form.company_weekly_off;
  const makeDefault = (shift: Shift) => ask({
    title: `Make ${shift.name} the default?`,
    description: "Everyone without a shift of their own moves to this one.",
    confirm: "Make default",
    tone: "primary",
    wait: true,
    run: async () => {
      await act("shift-default", { id: shift.id }, { done: `${shift.name} is the default now.` });
    },
  });
  const remove = (shift: Shift) => ask({
    title: `Remove ${shift.name}?`,
    description: "Nobody can be put on this shift any more. Days already worked stay as they are.",
    confirm: "Remove",
    tone: "danger",
    wait: true,
    run: async () => {
      await act("shift-remove", { id: shift.id }, { done: "Shift removed." });
    },
  });

  return (
    <Card title="Shifts" note="Make each shift once, then pick it for people. Anyone without one is on the default."
      right={data.can_shifts ? (
        <button type="button" className="btn-primary min-h-10" onClick={() => setForm("new")}>Add a shift</button>
      ) : null}>
      {data.shifts.length ? (
        <Table minWidth={940} head={["Name", "Type", "Times", "Half-day split", "Late", "Break", "Weekly off", "People",
          <span key="act" className="sr-only">Actions</span>]}>
          {data.shifts.map((s) => (
            <tr key={s.id}>
              <td><span className="font-semibold">{s.name}</span> {s.default ? <Badge kind="good">Default</Badge> : null}</td>
              <td>{s.flexible ? "Flexible" : "Fixed"}</td>
              <td>{s.times}</td>
              <td>{s.split || "–"}{s.split_middle ? <span className="text-ink-muted"> (middle)</span> : null}</td>
              <td>{s.late}</td>
              <td>{s.break || "none"}</td>
              <td>{s.weekly_off || <span className="text-ink-muted">company rule ({companyRule})</span>}</td>
              <td>{s.people}</td>
              <td>
                <div className="flex gap-1.5">
                  {s.can_edit ? <RowButton label={`Edit ${s.name}`} disabled={busy !== null} onClick={() => setForm(s)}>Edit</RowButton> : null}
                  {s.can_default ? (
                    <RowButton label={`Make ${s.name} the default`} disabled={busy !== null}
                      onClick={() => makeDefault(s)}>
                      Make default
                    </RowButton>
                  ) : null}
                  {s.can_remove ? (
                    <RowButton label={`Remove ${s.name}`} disabled={busy !== null} onClick={() => remove(s)}>
                      Remove
                    </RowButton>
                  ) : null}
                </div>
              </td>
            </tr>
          ))}
        </Table>
      ) : <Empty>No shifts yet.</Empty>}

      <details className="mt-3 text-sm text-ink-secondary">
        <summary className="min-h-10 cursor-pointer py-2 font-semibold text-primary">How shifts work</summary>
        <ul className="list-disc space-y-1 pl-5">
          <li><b>Fixed:</b> a start and an end. Late after the minutes you set. The half-day split is used for half-day leave.</li>
          <li>
            <b>Flexible:</b> hours per day. Fewer hours show as &quot;Short hours&quot;, less than half counts as a half day, more is overtime.
          </li>
          <li><b>Several check-ins a day</b> add up, for both kinds.</li>
          <li><b>Break:</b> a fixed break is taken off the hours. A marked break longer than allowed shows as &quot;Long break&quot;.</li>
          {can("roster") ? (
            <li>
              <b>Shifts that change by day:</b> set each person&apos;s day on the{" "}
              <Link href={`${ROOT}/roster`} className="font-semibold text-primary underline">Roster</Link>.
            </li>
          ) : null}
        </ul>
      </details>

      {form ? (
        <ShiftDialog shift={form === "new" ? undefined : form.edit} weeklyOffs={data.form.weekly_offs} companyRule={companyRule}
          act={act} busy={busy} onClose={() => setForm(null)} />
      ) : null}
      {modal}
    </Card>
  );
}
