import type { ReactNode } from "react";
import { TextField } from "../forms";
import { SwitchRow } from "../parts";
import type { Limits } from "./types";

/** The whole form as texts, as the server takes it (switches "1" / "0"), and how to change one of them. */
export interface SettingsForm {
  draft: Record<string, string>;
  set: (key: string, value: string) => void;
  limits: Limits;
}

interface Props {
  f: SettingsForm;
  name: string;
  label: string;
  hint?: ReactNode;
}

export function SwitchSetting({ f, name, label, hint }: Props) {
  return <SwitchRow label={label} note={hint} on={f.draft[name] === "1"} onChange={(on) => f.set(name, on ? "1" : "0")} />;
}

export function NumberSetting({ f, name, label, hint }: Props) {
  return (
    <TextField label={label} hint={hint} type="number" className="max-w-40" value={f.draft[name]} onChange={(v) => f.set(name, v)}
      {...f.limits[name]}
      required // an empty number would be saved as the smallest one
    />
  );
}

export function TextSetting({ f, name, label, hint, placeholder }: Props & { placeholder?: string }) {
  return (
    <TextField label={label} hint={hint} value={f.draft[name]} onChange={(v) => f.set(name, v)} placeholder={placeholder} />
  );
}

export function PhonesSetting({ hint, ...props }: Props) {
  return (
    <TextSetting
      {...props}
      placeholder="919876543210"
      hint={<>{hint} Full numbers with country code, a comma between two. A number that is not complete is not saved.</>}
    />
  );
}

export function TimeSetting({ f, name, label }: Props) {
  return (
    <TextField label={label} type="time" className="max-w-40" value={f.draft[name]} onChange={(v) => f.set(name, v)} required />
  );
}
