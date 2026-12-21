"use client";

import { useState } from "react";
import { Badge, Card, Empty, Table } from "../parts";
import type { Changes } from "../context";
import { Choice, Dialog, RowButton, TextField } from "../forms";
import type { LeaveType } from "./types";

/** The kinds of leave people can ask for. None is ever deleted: old leave keeps its type. */
export function LeaveTypes({ types, act, busy }: Changes & { types: LeaveType[] }) {
  const [open, setOpen] = useState<LeaveType | "new" | null>(null);
  return (
    <Card title="Leave types" note="A type you don't use any more is switched off, not deleted."
      right={<button type="button" className="btn-secondary min-h-10" onClick={() => setOpen("new")}>Add a type</button>}>
      {types.length ? (
        <Table minWidth={760}
          head={["Name", "Days a year", "Carry forward", "Pay", "Shown to staff", <span key="act" className="sr-only">Actions</span>]}>
          {types.map((t) => (
            <tr key={t.id}>
              <td className="font-semibold">{t.name}</td>
              <td>{t.comp_off ? "Earned by working an off day" : t.per_year || "No limit"}</td>
              <td>{t.comp_off ? "–" : t.carry_max ? `up to ${t.carry_max} days` : "none"}</td>
              <td>{t.paid ? "Paid" : "Loss of pay"}</td>
              <td><Badge kind={t.active ? "good" : ""}>{t.active ? "On" : "Off"}</Badge></td>
              <td><RowButton label={`Edit ${t.name}`} disabled={busy !== null} onClick={() => setOpen(t)}>Edit</RowButton></td>
            </tr>
          ))}
        </Table>
      ) : <Empty>No leave types yet.</Empty>}
      <p className="mt-3 text-xs text-ink-muted">
        Comp-off is earned by working a weekly off or holiday, when the extra pay for it (Settings) is 0×.
        Carry forward: unused days move to next year, at most the number given.
      </p>
      {open ? <TypeDialog type={open === "new" ? undefined : open} act={act} busy={busy} onClose={() => setOpen(null)} /> : null}
    </Card>
  );
}

function TypeDialog({ type, act, busy, onClose }: Changes & { type?: LeaveType; onClose: () => void }) {
  const [name, setName] = useState(type?.name ?? "");
  const [kind, setKind] = useState<"leave" | "comp_off">(type?.comp_off ? "comp_off" : "leave");
  const [perYear, setPerYear] = useState(String(type?.per_year ?? 0));
  const [carryMax, setCarryMax] = useState(String(type?.carry_max ?? 0));
  const [paid, setPaid] = useState<"1" | "0">(type && !type.paid ? "0" : "1");
  const [active, setActive] = useState<"1" | "0">(type && !type.active ? "0" : "1");

  const save = async () => {
    const form = { id: type?.id, name, kind, per_year: perYear, carry_max: carryMax, paid, active };
    if (await act("leave-type", form, { done: "Leave type saved." })) onClose();
  };

  return (
    <Dialog title={type ? `Change ${type.name}` : "Add a leave type"} submit="Save" busy={busy !== null} onSubmit={() => void save()}
      onClose={onClose}
      note={type ? "A new name also shows on the leave already taken." : null}>
      <TextField wide required label="Name" maxLength={40} placeholder="Maternity leave" value={name} onChange={setName} />
      {type ? (
        <Choice label="Kind" value={kind} onChange={setKind}
          options={[{ value: "leave", label: "Leave" }, { value: "comp_off", label: "Comp-off (earned by working an off day)" }]} />
      ) : null}
      {kind === "leave" ? (
        <>
          <TextField type="number" min={0} max={365} step={0.5} label="Days a year" hint="0 = no limit." value={perYear} onChange={setPerYear} />
          <TextField type="number" min={0} max={365} step={0.5} label="Carry forward, at most (days)" value={carryMax} onChange={setCarryMax} />
        </>
      ) : null}
      <Choice label="Pay" value={paid} onChange={setPaid} options={[{ value: "1", label: "Paid" }, { value: "0", label: "Loss of pay" }]} />
      {type ? (
        <Choice label="Shown to staff" value={active} onChange={setActive} options={[{ value: "1", label: "On" }, { value: "0", label: "Off" }]} />
      ) : null}
    </Dialog>
  );
}
