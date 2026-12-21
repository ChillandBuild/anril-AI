"use client";

import { useState } from "react";
import type { Changes } from "../context";
import { busyLabel, TextField } from "../forms";
import { Card } from "../parts";
import { metres, NetField, PointField, RadiusField, type Radius } from "./fields";

/** office-add: name, latlng, radius_m, office_ips, leave_to */
export function AddOffice({ radius, myNet, first, busy, act }: Changes & {
  radius: Radius;
  myNet: string;
  first: boolean;
}) {
  const empty = { name: "", latlng: "", radius_m: String(radius.usual), office_ips: "", leave_to: "" };
  const [open, setOpen] = useState(first);
  const [form, setForm] = useState(empty);
  const set = (key: keyof typeof empty) => (value: string) => setForm((now) => ({ ...now, [key]: value }));

  if (!open) {
    return <button type="button" className="btn-primary min-h-10" onClick={() => setOpen(true)}>Add an office</button>;
  }
  return (
    <Card title="Add an office / branch">
      <form
        className="grid gap-4 sm:grid-cols-2"
        onSubmit={async (e) => {
          e.preventDefault();
          if (await act("office-add", form, { done: "Office added." })) {
            setForm(empty);
            setOpen(false);
          }
        }}
      >
        <TextField label="Name" value={form.name} required placeholder="Erode branch" onChange={set("name")} />
        <RadiusField value={form.radius_m} onChange={set("radius_m")} radius={radius} />
        <PointField value={form.latlng} onChange={set("latlng")} radius={metres(form.radius_m)} />
        <NetField label="Office WiFi address(es)" value={form.office_ips} onChange={set("office_ips")} myNet={myNet} />
        <TextField label="Leave approver number(s)" value={form.leave_to} inputMode="tel" placeholder="919876543210"
          onChange={set("leave_to")}
          hint="Get this branch's leave requests on WhatsApp. Empty = the company approver in Settings." />
        <div className="flex items-end gap-2 sm:col-span-2">
          <button type="submit" className="btn-primary min-h-10" disabled={busy !== null}>
            {busyLabel(busy, "office-add", "Save office", "Saving…")}
          </button>
          {first ? null : <button type="button" className="btn-ghost min-h-10" onClick={() => setOpen(false)}>Cancel</button>}
        </div>
      </form>
    </Card>
  );
}
