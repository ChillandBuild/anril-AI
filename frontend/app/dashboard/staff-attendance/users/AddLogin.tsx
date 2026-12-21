import { useState, type FormEvent } from "react";
import { SegmentedControl } from "@/components/ui/SegmentedControl";
import { Select } from "@/components/ui/Select";
import { busyLabel, options } from "../forms";
import { Field } from "../parts";
import { LoginFields, type LoginDraft } from "./LoginFields";
import type { FormProps } from "./types";

/** user-add: a member of the client's Anril team, or somebody with a WhatsApp number only. */
export function AddLogin({ data, act, busy, onClose }: FormProps) {
  const [kind, setKind] = useState<"team" | "whatsapp">("team");
  const [member, setMember] = useState("");
  const [staff, setStaff] = useState("");
  const [draft, setDraft] = useState<LoginDraft>({ name: "", role: "hr", branch_id: "", phone: "" });
  const change = (patch: Partial<LoginDraft>) => setDraft((d) => ({ ...d, ...patch }));

  const pick = (id: string) => {
    const nameOf = (one: string) => data.team.find((m) => m.anril_user_id === one)?.name ?? "";
    // A name they typed stays; the name of the member picked before does not.
    if (!draft.name || draft.name === nameOf(member)) change({ name: nameOf(id) });
    setMember(id);
  };

  const save = async (e: FormEvent) => {
    e.preventDefault();
    const form = { ...draft, anril_user_id: kind === "team" ? member : "", staff_id: staff };
    if (await act("user-add", form, { done: `${draft.name.trim()} is added.` })) onClose();
  };

  const nobodyLeft = kind === "team" && !data.team.length;
  return (
    <form onSubmit={(e) => void save(e)} aria-label="Add a person" className="mt-4 space-y-4 border-t border-border-subtle pt-4">
      <SegmentedControl
        aria-label="How they use it"
        value={kind}
        onChange={setKind}
        options={[{ value: "team", label: "Signs in to Anril" }, { value: "whatsapp", label: "WhatsApp only" }]}
      />
      {nobodyLeft ? (
        <p className="text-sm text-ink-muted">
          Everybody in your Anril team is in the list already. Make a new login on the Roles &amp; access page first.
        </p>
      ) : (
        <div className="grid gap-4 sm:grid-cols-2">
          {kind === "team" ? (
            <Field label="Team member">
              <Select
                value={member}
                onChange={pick}
                options={data.team.map((m) => ({ value: m.anril_user_id, label: `${m.name} (${m.role})` }))}
                placeholder="Pick a person"
              />
            </Field>
          ) : null}
          <LoginFields
            draft={draft}
            onChange={change}
            data={data}
            phoneHint={`${kind === "team" ? "To approve from WhatsApp." : "They approve from this number."} Full number with country code.`}
          />
          <Field label="Also on staff as" hint="So they can never approve their own leave.">
            <Select value={staff} onChange={setStaff} options={options(data.staff)} />
          </Field>
        </div>
      )}
      <div className="flex gap-2">
        {nobodyLeft ? null : (
          <button type="submit" className="btn-primary min-h-10" disabled={busy !== null || (kind === "team" && !member)}>
            {busyLabel(busy, "user-add", "Add", "Saving…")}
          </button>
        )}
        <button type="button" className="btn-ghost min-h-10" onClick={onClose}>Cancel</button>
      </div>
    </form>
  );
}
