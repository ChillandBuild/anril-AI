"use client";

import { useState } from "react";
import { Select } from "@/components/ui/Select";
import { Field } from "../parts";
import type { Changes } from "../context";
import { Choice, Dialog, options, TextField } from "../forms";
import type { LeaveScreen } from "./types";

type Half = "" | "first" | "second";

/** Leave put in for someone: approved straight away. */
export function AddLeave({ people, types, act, busy, onClose }: Changes & Pick<LeaveScreen, "people" | "types"> & { onClose: () => void }) {
  const [staff, setStaff] = useState("");
  const [type, setType] = useState(types[0] ?? "");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [half, setHalf] = useState<Half>("");
  const [reason, setReason] = useState("");
  const allowed = people.filter((p) => p.can_add);
  const oneDay = !!from && from === to;

  const start = (day: string) => {
    setFrom(day);
    if (!to || to < day) setTo(day);
  };
  const save = async () => {
    const form = { staff_id: staff, type, from_day: from, to_day: to, half: oneDay ? half : "", reason };
    if (await act("leave-add", form, { done: "Leave added." })) onClose();
  };

  return (
    <Dialog title="Add leave" submit="Add leave" busy={busy !== null} onSubmit={() => void save()} onClose={onClose}
      note={<p>
        It is approved straight away.
        {allowed.length < people.length ? " People whose leave someone else must approve are not in the list." : ""}
      </p>}>
      <Field label="Person">
        <Select aria-label="Person" value={staff} onChange={setStaff} placeholder="Pick a person" options={options(allowed)} />
      </Field>
      <Field label="Type">
        <Select aria-label="Type" value={type} onChange={setType} options={types.map((t) => ({ value: t, label: t }))} />
      </Field>
      <TextField required type="date" label="From" value={from} onChange={start} />
      <TextField required type="date" label="To" min={from} value={to} onChange={setTo} />
      {oneDay ? (
        <Choice label="Half day" value={half} onChange={setHalf}
          options={[
            { value: "", label: "No, the whole day" }, { value: "first", label: "First half off" }, { value: "second", label: "Second half off" },
          ]} />
      ) : null}
      <TextField wide label="Reason (optional)" maxLength={200} value={reason} onChange={setReason} />
    </Dialog>
  );
}
