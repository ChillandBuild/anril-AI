"use client";

import Link from "next/link";
import { useState } from "react";
import { Pagination, usePagedList } from "@/components/ui/Pagination";
import { Select } from "@/components/ui/Select";
import { cn } from "@/lib/utils";
import { Badge, Card, Empty, Table } from "../parts";
import type { Changes } from "../context";
import { AskDialog, options, RowButton } from "../forms";
import { AddLeave } from "./AddLeave";
import { DecideButtons, type Decide } from "./Pending";
import { STATUS_NAME, type Leave, type LeaveScreen } from "./types";

const MOST_REQUESTS = 200; // views.leave sends no more

/** All leave and all other requests, by status and person. address: this page with another filter. */
export function LeaveList({ data, act, busy, address, onPerson, onDecide }: Changes & {
  data: LeaveScreen; address: (status: string, staff: string) => string; onPerson: (staff: string) => void; onDecide: Decide;
}) {
  const [cancelling, setCancelling] = useState<Leave | null>(null);
  const [adding, setAdding] = useState(false);
  const staff = data.staff ? String(data.staff) : "";
  const filter = `${data.status}|${staff}`;
  const leaves = usePagedList(data.leaves, filter);
  const requests = usePagedList(data.requests, filter);

  const cancel = async (leave: Leave, reason: string) => {
    if (await act("leave-cancel", { id: leave.id, reason }, { done: "Leave cancelled." })) setCancelling(null);
  };

  return (
    <Card title="Leave" right={<button type="button" className="btn-primary min-h-10" onClick={() => setAdding(true)}>Add leave</button>}>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <nav aria-label="Leave by status" className="flex max-w-full gap-1 overflow-x-auto">
          {data.tabs.map(({ key, n }) => (
            <Link key={key} href={address(key, staff)} replace scroll={false} aria-current={key === data.status ? "page" : undefined}
              className={cn("inline-flex min-h-10 items-center whitespace-nowrap rounded-lg px-3 text-sm font-semibold",
                key === data.status ? "bg-primary-50 text-primary underline underline-offset-4"
                  : "text-ink-muted hover:bg-surface-mid hover:text-ink")}>
              {STATUS_NAME[key]}{n === null ? "" : ` (${n})`}
            </Link>
          ))}
        </nav>
        <Select aria-label="Person" className="sm:w-56" value={staff} onChange={onPerson} placeholder="Someone who left"
          options={[{ value: "", label: "Everyone" }, ...options(data.people)]} />
      </div>

      {leaves.total ? (
        <Table minWidth={960}
          head={["Person", "Type", "Dates", "Days", "Reason", "Status", "From", <span key="act" className="sr-only">Answer</span>]}>
          {leaves.pageItems.map((lv) => {
            const waiting = lv.can_decide ? data.pending.find((it) => !it.request && it.id === lv.id) : undefined;
            return (
              <tr key={lv.id}>
                <td className="font-semibold">{lv.name}</td>
                <td>{lv.type}</td>
                <td>{lv.dates}</td>
                <td>{lv.days}</td>
                <td className="max-w-64 break-words">{lv.reason}</td>
                <td><Badge kind={lv.status}>{STATUS_NAME[lv.status]}</Badge></td>
                <td className="text-xs text-ink-muted">{lv.from}</td>
                <td className="space-y-1">
                  {lv.decided ? <span className="block text-xs text-ink-muted">{lv.decided}</span> : null}
                  {waiting ? <DecideButtons item={waiting} busy={busy} onDecide={onDecide} /> : null}
                  {lv.can_cancel ? (
                    <RowButton label={`Cancel leave: ${lv.name}, ${lv.dates}`} disabled={busy !== null} onClick={() => setCancelling(lv)}>
                      Cancel leave
                    </RowButton>
                  ) : null}
                </td>
              </tr>
            );
          })}
        </Table>
      ) : <Empty>No leave here.</Empty>}
      <Pagination page={leaves.page} total={leaves.total} onPageChange={leaves.setPage} noun="leaves" />

      <h3 className="mb-2 mt-5 font-display text-sm font-bold text-ink">Permission, correction and other requests</h3>
      {requests.total ? (
        <Table minWidth={760} head={["Person", "Kind", "When", "Reason", "Status", "Answered"]}>
          {requests.pageItems.map((r) => (
            <tr key={r.id}>
              <td className="font-semibold">{r.name}</td>
              <td>{r.kind}</td>
              <td>{r.when}</td>
              <td className="max-w-64 break-words">{r.reason}</td>
              <td><Badge kind={r.status}>{STATUS_NAME[r.status]}</Badge></td>
              <td className="text-xs text-ink-muted">{r.decided}</td>
            </tr>
          ))}
        </Table>
      ) : <Empty>No requests here.</Empty>}
      <Pagination page={requests.page} total={requests.total} onPageChange={requests.setPage} noun="requests" />
      {requests.total >= MOST_REQUESTS ? (
        <p className="text-xs text-ink-muted">Only the newest {MOST_REQUESTS} are shown. Pick a person to see older ones.</p>
      ) : null}

      {adding ? <AddLeave people={data.people} types={data.types} act={act} busy={busy} onClose={() => setAdding(false)} /> : null}
      {cancelling ? (
        <AskDialog title={`Cancel this leave of ${cancelling.name}?`} submit="Cancel leave" danger busy={busy !== null}
          note={`${cancelling.type}, ${cancelling.dates}. The days go back to the balance and ${cancelling.name} gets a message on WhatsApp.`}
          field={{ label: "Why is it cancelled?", required: true, minLength: 3, maxLength: 200,
            hint: "It is kept in this list and in the change log." }}
          onSave={(reason) => void cancel(cancelling, reason)} onClose={() => setCancelling(null)} />
      ) : null}
    </Card>
  );
}
