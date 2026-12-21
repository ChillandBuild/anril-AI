"use client";

import { Pagination, usePagedList } from "@/components/ui/Pagination";
import { Card, Empty, Table } from "../parts";
import { busyLabel, RowButton, useAsk } from "../forms";
import type { Decision, Waiting } from "./types";

export type Decide = (item: Waiting, decision: Decision) => void;

export function DecideButtons({ item, busy, onDecide }: { item: Waiting; busy: string | null; onDecide: Decide }) {
  if (!item.can_decide) return <span className="text-xs text-ink-muted">{item.why_not}</span>;
  const button = (decision: Decision, text: string, label: string) => (
    <RowButton label={`${label}: ${item.name}, ${item.type}, ${item.when}`} primary={decision === "approved"} disabled={busy !== null}
      onClick={() => onDecide(item, decision)}>
      {busyLabel(busy, `${item.key}:${decision}`, text, "Saving…")}
    </RowButton>
  );
  return <div className="flex gap-1.5">{button("approved", item.approve, item.approve)}{button("rejected", "Reject", "Reject")}</div>;
}

/** Everything that waits for a yes or no: leave, permission, correction and other requests, oldest first. */
export function Pending({ items, approveAll, busy, onDecide, onApproveAll }: {
  items: Waiting[]; approveAll: string[]; busy: string | null; onDecide: Decide; onApproveAll: () => Promise<void>;
}) {
  const { ask, modal } = useAsk(busy !== null);
  const { page, setPage, pageItems, total } = usePagedList(items);
  return (
    <Card title={`Waiting for an answer (${total})`}
      right={approveAll.length ? (
        <button type="button" className="btn-primary min-h-10" disabled={busy !== null} onClick={() => ask({
          title: `Approve all ${approveAll.length}?`,
          description: "This says yes to every request you may answer, on all pages of the list. Each person gets a message on WhatsApp.",
          confirm: "Approve all",
          tone: "primary",
          wait: true,
          run: async () => {
            await onApproveAll();
          },
        })}>
          Approve all ({approveAll.length})
        </button>
      ) : null}>
      {total ? (
        <Table minWidth={900} head={["Person", "Type", "When", "Reason", "Balance", "Step", <span key="act" className="sr-only">Answer</span>]}>
          {pageItems.map((item) => (
            <tr key={item.key}>
              <td className="font-semibold">{item.name}</td>
              <td>{item.type}</td>
              <td>{item.when}</td>
              <td className="max-w-64 break-words">{item.reason}</td>
              <td>{item.balance}</td>
              <td className="text-xs text-ink-muted">{item.step}</td>
              <td><DecideButtons item={item} busy={busy} onDecide={onDecide} /></td>
            </tr>
          ))}
        </Table>
      ) : <Empty>Nothing is waiting.</Empty>}
      <Pagination page={page} total={total} onPageChange={setPage} noun="requests" />
      {modal}
    </Card>
  );
}
