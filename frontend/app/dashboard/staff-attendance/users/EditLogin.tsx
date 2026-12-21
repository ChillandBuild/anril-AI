import { useState, type FormEvent } from "react";
import { Select } from "@/components/ui/Select";
import { busyLabel, options } from "../forms";
import { Field } from "../parts";
import { LoginFields, type LoginDraft } from "./LoginFields";
import type { FormProps, Login } from "./types";

/** One login: user-update (what it is) and user-staff (which staff member it is), each with its own Save. */
export function EditLogin({ u, data, act, busy, onClose }: FormProps & { u: Login }) {
  const was: LoginDraft = { name: u.name, role: u.role, branch_id: u.branch_id ? String(u.branch_id) : "", phone: u.phone };
  const [draft, setDraft] = useState(was);
  const linked = u.staff_id ? String(u.staff_id) : "";
  const [staff, setStaff] = useState(linked);

  const saveLogin = async (e: FormEvent) => {
    e.preventDefault();
    // Only what was changed: a field that is not sent stays as it is on the server.
    const changed = Object.fromEntries(Object.entries(draft).filter(([key, value]) => value !== was[key as keyof LoginDraft]));
    if (await act("user-update", { id: u.id, ...changed }, { done: "Saved." })) onClose();
  };
  const saveStaff = async (e: FormEvent) => {
    e.preventDefault();
    if (await act("user-staff", { id: u.id, staff_id: staff }, { done: "Staff record saved." })) onClose();
  };

  return (
    <div className="mt-3 space-y-4 rounded-xl bg-surface-subtle p-4">
      <form onSubmit={(e) => void saveLogin(e)} aria-label={`Edit ${u.name}`} className="space-y-4">
        <div className="grid gap-4 sm:grid-cols-2">
          <LoginFields
            draft={draft}
            onChange={(patch) => setDraft((d) => ({ ...d, ...patch }))}
            data={data}
            phoneOnly={!u.can_role}
            phoneHint={`Full number with country code.${u.can_role ? "" : " Name and role of this login can't be changed here."}`}
          />
        </div>
        <div className="flex gap-2">
          <button type="submit" className="btn-primary min-h-10" disabled={busy !== null}>
            {busyLabel(busy, "user-update", "Save", "Saving…")}
          </button>
          <button type="button" className="btn-ghost min-h-10" onClick={onClose}>Close</button>
        </div>
      </form>

      <form
        onSubmit={(e) => void saveStaff(e)}
        aria-label={`Staff record of ${u.name}`}
        className="flex flex-wrap items-end gap-3 border-t border-border-subtle pt-4"
      >
        <Field
          label="Also on staff as"
          className="min-w-0 flex-1 basis-60"
          hint="Found by the WhatsApp number on its own. Pick the person here when their staff number is another one."
        >
          {/* A linked person who has left is not among the choices: then their name is the placeholder. */}
          <Select value={staff} onChange={setStaff} options={options(data.staff)} placeholder={u.own_staff} />
        </Field>
        <button type="submit" className="btn-secondary min-h-10" disabled={busy !== null || staff === linked}>
          {busyLabel(busy, "user-staff", "Save staff record", "Saving…")}
        </button>
      </form>
    </div>
  );
}
