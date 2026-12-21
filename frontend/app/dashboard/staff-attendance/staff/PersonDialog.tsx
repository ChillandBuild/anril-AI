"use client";

import { useState } from "react";
import { CheckField } from "@/components/ui/controls";
import { Select } from "@/components/ui/Select";
import { Field } from "../parts";
import type { Changes } from "../context";
import { Choice, Dialog, options, TextField } from "../forms";
import type { Person, PersonEdit, StaffScreen } from "./types";
import { WeeklyOffField } from "./WeeklyOffField";

const text = (value: string | number | null) => (value === null ? "" : String(value));

/** Add someone (no person) or change one. The server knows a person by the number, so a change can't touch it. */
export function PersonDialog({ data, person, act, busy, onSaved, onClose }: Changes & {
  data: StaffScreen; person?: Person; onSaved: (name: string, welcome?: "sent" | "failed") => void; onClose: () => void;
}) {
  const { form, shows_salary } = data;
  const [typed, setTyped] = useState<PersonEdit>(person?.edit ?? {
    name: "", phone: "", branch_id: form.offices[0]?.value ?? "", shift_id: "", team: "", field_staff: false, level: "staff",
    weekly_off: "default", joined_on: "", monthly_salary: null,
  });
  const set = <K extends keyof PersonEdit>(key: K) => (value: PersonEdit[K]) => setTyped((old) => ({ ...old, [key]: value }));
  // A branch manager is not offered HR, but someone already HR stays HR when they save: show it, picked and greyed out.
  const kept = person && !form.levels.some((l) => String(l.value) === person.edit.level)
    ? [{ value: person.edit.level, label: person.level, disabled: true }] : [];

  const save = async () => {
    const { monthly_salary, ...rest } = typed;
    const saved = await act("staff-add", shows_salary ? { ...rest, monthly_salary } : rest, { done: `${typed.name.trim()} is saved.` });
    if (saved) onSaved(typed.name.trim(), saved.welcome);
  };

  return (
    <Dialog title={person ? `Change ${person.name}` : "Add a person"} submit="Save" busy={busy !== null} onSubmit={() => void save()}
      onClose={onClose}
      note={person ? null : <p>Only people added here can mark attendance. A number that is already in the list changes that person.</p>}>
      {person?.left_on ? (
        <p className="rounded-xl bg-amber-50 p-3 text-sm text-amber-900 sm:col-span-2" role="note">
          {person.name} is leaving after {person.left_on}. Saving here cancels that: remove them again afterwards.
        </p>
      ) : null}
      <TextField label="Name" required maxLength={60} value={typed.name} onChange={set("name")} />
      <TextField label="WhatsApp number" required inputMode="tel" placeholder="919876543210" readOnly={!!person} value={typed.phone}
        onChange={set("phone")}
        hint={person ? "New number? Remove this person and add the new number." : "A 10-digit number is taken as Indian (+91)."} />
      <Field label="Office">
        <Select aria-label="Office" value={text(typed.branch_id)} onChange={set("branch_id")} options={options(form.offices)} />
      </Field>
      <Field label="Shift">
        <Select aria-label="Shift" value={text(typed.shift_id)} onChange={set("shift_id")} options={options(form.shifts)} />
      </Field>
      <TextField label="Team (optional)" maxLength={40} placeholder="Sales" value={typed.team} onChange={set("team")} suggestions={data.teams} />
      <TextField label="Joined on" type="date" value={typed.joined_on} onChange={set("joined_on")}
        hint={`Days before it are not counted. Empty = ${person ? "no change" : "today"}.`} />
      {shows_salary ? (
        <TextField label="Monthly salary ₹" type="number" min={0} step="any" placeholder="18000" value={typed.monthly_salary ?? ""}
          onChange={set("monthly_salary")} hint={person ? "Empty = no change." : "You can add it later."} />
      ) : null}
      <CheckField className="sm:col-span-2" checked={typed.field_staff} onChange={set("field_staff")} label="Field staff"
        description="They work outside: no office or WiFi check." />
      <Choice label="Leave level" value={typed.level} onChange={set("level")} options={[...options(form.levels), ...kept]}
        hint="Who approves their leave. Staff: the office's approver. Branch manager: HR. HR: the owner." />
      <WeeklyOffField value={typed.weekly_off} follow="default" followLabel="Company / shift rule" now={person?.weekly_off}
        hint={`Company rule now: ${form.company_weekly_off}.`} suggestions={form.weekly_offs} onChange={set("weekly_off")} />
    </Dialog>
  );
}
