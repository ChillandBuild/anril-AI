import { useId } from "react";
import { SegmentedControl } from "@/components/ui/SegmentedControl";
import { Select } from "@/components/ui/Select";
import { Field } from "../parts";
import { options, TextField } from "../forms";
import type { LoginsData } from "./types";

export interface LoginDraft {
  name: string;
  role: string;
  branch_id: string;
  phone: string;
}

/** What a login is: name, role, office, WhatsApp number. phoneOnly: only the number may be changed. */
export function LoginFields({ draft, onChange, data, phoneOnly = false, phoneHint }: {
  draft: LoginDraft;
  onChange: (patch: Partial<LoginDraft>) => void;
  data: LoginsData;
  phoneOnly?: boolean;
  phoneHint: string;
}) {
  const roleLabel = useId();
  return (
    <>
      {phoneOnly ? null : (
        <>
          <TextField label="Name" value={draft.name} onChange={(name) => onChange({ name })} maxLength={60} required />
          <div className="text-sm">
            <p id={roleLabel} className="mb-1 font-semibold text-ink">Role</p>
            <SegmentedControl
              aria-labelledby={roleLabel}
              value={draft.role}
              onChange={(role) => onChange({ role })}
              options={options(data.roles)}
            />
          </div>
          {draft.role === "branch_manager" ? (
            <Field label="Office" hint="They only see this office.">
              <Select
                value={draft.branch_id}
                onChange={(branch_id) => onChange({ branch_id })}
                options={options(data.offices)}
                placeholder="Pick the office"
              />
            </Field>
          ) : null}
        </>
      )}
      <TextField label="WhatsApp number" hint={phoneHint} type="tel" autoComplete="off" value={draft.phone}
        onChange={(phone) => onChange({ phone })} placeholder="919876543210" />
    </>
  );
}
