"use client";

import { useState } from "react";
import { Pagination, usePagedList } from "@/components/ui/Pagination";
import { Card, Empty, Table } from "../parts";
import type { Changes } from "../context";
import { busyLabel, RowButton, TextField, useAsk } from "../forms";
import type { Holiday } from "./types";

export function Holidays({ holidays, act, busy }: Changes & { holidays: Holiday[] }) {
  const [day, setDay] = useState("");
  const [name, setName] = useState("");
  const { ask, modal } = useAsk(busy !== null);
  const { page, setPage, pageItems, total } = usePagedList(holidays);

  const add = async () => {
    if (!(await act("holiday-add", { day, name }, { done: "Holiday added." }))) return;
    setDay("");
    setName("");
  };
  const remove = (holiday: Holiday) => ask({
    title: `Delete ${holiday.name}?`,
    description: `${holiday.label} becomes a normal working day. Who does not come is absent.`,
    confirm: "Delete",
    tone: "danger",
    wait: true,
    run: async () => {
      await act("holiday-delete", { day: holiday.day }, { done: "Holiday deleted." });
    },
  });

  return (
    <Card title="Company holidays" note="Nobody is absent on these days.">
      <form className="mb-3 flex flex-wrap items-end gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          if (busy === null) void add();
        }}>
        <TextField required type="date" label="Day" value={day} onChange={setDay} />
        <TextField required label="Name" maxLength={40} placeholder="Pongal" value={name} onChange={setName} />
        <button type="submit" className="btn-primary min-h-10" disabled={busy !== null}>
          {busyLabel(busy, "holiday-add", "Add holiday", "Saving…")}
        </button>
      </form>
      {total ? (
        <Table minWidth={360} head={["Day", "Holiday", <span key="act" className="sr-only">Actions</span>]}>
          {pageItems.map((h) => (
            <tr key={h.day}>
              <td className="whitespace-nowrap">{h.label}</td>
              <td className="font-semibold">{h.name}</td>
              <td><RowButton label={`Delete ${h.name}, ${h.label}`} disabled={busy !== null} onClick={() => remove(h)}>Delete</RowButton></td>
            </tr>
          ))}
        </Table>
      ) : <Empty>No holidays added.</Empty>}
      <Pagination page={page} total={total} onPageChange={setPage} noun="holidays" />
      {modal}
    </Card>
  );
}
