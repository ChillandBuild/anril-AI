"use client";

import { useState } from "react";
import { Choice, Dialog, TextField } from "../forms";
import type { Changes } from "../context";
import type { ShiftEdit } from "./types";
import { WeeklyOffField } from "./WeeklyOffField";

const NEW: ShiftEdit = {
  id: "", name: "", kind: "fixed", start_time: "", end_time: "", split_time: "", grace_min: 10, hours_needed: "", window_start: "",
  window_end: "", break_mode: "none", break_min: "", weekly_off: "",
};

/** Add a shift (no `shift`) or change one. */
export function ShiftDialog({ shift = NEW, weeklyOffs, companyRule, act, busy, onClose }: Changes & {
  shift?: ShiftEdit; weeklyOffs: string[]; companyRule: string; onClose: () => void;
}) {
  const [typed, setTyped] = useState(shift);
  const set = <K extends keyof ShiftEdit>(key: K) => (value: ShiftEdit[K]) => setTyped((old) => ({ ...old, [key]: value }));
  const save = async () => {
    if (await act("shift-save", { ...typed }, { done: "Shift saved." })) onClose();
  };

  return (
    <Dialog title={shift.id ? `Change ${shift.name}` : "Add a shift"} note={shift.id ? "Everyone on this shift changes with it." : null}
      submit={shift.id ? "Save changes" : "Add shift"} busy={busy !== null} onSubmit={() => void save()} onClose={onClose}>
      <TextField wide required label="Name" maxLength={40} placeholder="General" value={typed.name} onChange={set("name")} />
      <Choice label="Type" value={typed.kind} onChange={set("kind")}
        options={[{ value: "fixed", label: "Fixed times" }, { value: "flexible", label: "Flexible hours" }]} />
      {typed.kind === "fixed" ? (
        <>
          <TextField required type="time" label="Starts" value={typed.start_time} onChange={set("start_time")} />
          <TextField required type="time" label="Ends" value={typed.end_time} onChange={set("end_time")}
            hint="Earlier than the start = night shift." />
          <TextField type="time" label="Half-day split" value={typed.split_time} onChange={set("split_time")}
            hint="Where a half-day leave cuts the shift. Empty = the middle." />
          <TextField type="number" min={0} max={120} label="Late after (minutes)" value={typed.grace_min} onChange={set("grace_min")} />
        </>
      ) : (
        <>
          <TextField wide required type="number" min={1} max={16} step={0.25} label="Hours per day" value={typed.hours_needed}
            onChange={set("hours_needed")} />
          <TextField type="time" label="Come in from" value={typed.window_start} onChange={set("window_start")} />
          <TextField type="time" label="Come in until" value={typed.window_end} onChange={set("window_end")}
            hint="Late only after this time. Leave both empty = never late." />
        </>
      )}
      <Choice label="Break" value={typed.break_mode} onChange={set("break_mode")}
        options={[{ value: "none", label: "None" }, { value: "fixed", label: "Fixed, unpaid" }, { value: "marked", label: "Marked by staff" }]}
        hint={typed.break_mode === "fixed" ? "Taken off the hours when staff did not mark a break."
          : typed.break_mode === "marked" ? "Staff get a Break button on WhatsApp after check-in." : null} />
      {typed.break_mode === "none" ? null : (
        <TextField type="number" min={typed.break_mode === "fixed" ? 1 : 0} max={240} required={typed.break_mode === "fixed"}
          label="Break minutes" value={typed.break_min} onChange={set("break_min")}
          hint={typed.break_mode === "marked" ? "The longest allowed. 0 = no limit." : null} />
      )}
      <WeeklyOffField value={typed.weekly_off} follow="" followLabel="Company rule" hint={`Company rule now: ${companyRule}.`}
        suggestions={weeklyOffs} onChange={set("weekly_off")} />
    </Dialog>
  );
}
