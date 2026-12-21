"use client";

import { Suspense } from "react";
import { toast } from "sonner";
import { useAct, useScreen } from "../context";
import { useFilters } from "../filters";
import { useAsk } from "../forms";
import { NotYet } from "../parts";
import { ROOT } from "../tabs";
import { Balances } from "./Balances";
import { Holidays } from "./Holidays";
import { LeaveList } from "./LeaveList";
import { LeaveTypes } from "./LeaveTypes";
import { Pending } from "./Pending";
import type { Decision, LeaveScreen, Waiting } from "./types";

export default function LeavePage() {
  return <Suspense><LeaveAndRequests /></Suspense>;
}

function address(status: string, staff: string): string {
  const query = new URLSearchParams();
  if (status) query.set("status", status);
  if (staff) query.set("staff", staff);
  const text = query.toString();
  return `${ROOT}/leave${text ? `?${text}` : ""}`;
}

function LeaveAndRequests() {
  const { get, set } = useFilters();
  const status = get("status");
  const { data, error, reload } = useScreen<LeaveScreen>("leave", { status, staff: get("staff") });
  const { act, busy } = useAct(reload);
  const { ask, modal } = useAsk(busy !== null);

  const decide = async (item: Waiting, decision: Decision) => {
    const saved = await act(item.request ? "request-decide" : "leave-decide", { id: item.id, d: decision },
      { key: `${item.key}:${decision}`, done: `Saved for ${item.name}.` });
    if (!saved) void reload(); // most often someone else was faster, on WhatsApp
  };
  const approveAll = async (keys: string[]) => {
    const answer = await act<{ done: number; skipped: number }>("approve-all", { items: keys.join(",") });
    if (!answer) return;
    if (answer.skipped) {
      toast.warning(`Approved ${answer.done}. ${answer.skipped} could not be approved: already answered, or not yours to answer.`);
    }
    else toast.success(`Approved ${answer.done}.`);
  };

  const reject = (item: Waiting) => ask({
    title: `Reject the request of ${item.name}?`,
    description: `${item.type}, ${item.when}. ${item.name} gets a message on WhatsApp. A no can't be changed later.`,
    confirm: "Reject",
    tone: "danger",
    wait: true,
    run: () => decide(item, "rejected"),
  });
  const onDecide = (item: Waiting, decision: Decision) => (decision === "rejected" ? reject(item) : void decide(item, decision));

  if (!data) return <NotYet error={error} onRetry={() => void reload()} />;
  return (
    <div>
      <div className="space-y-4">
        {error ? <NotYet error={error} onRetry={() => void reload()} /> : null}
        <Pending items={data.pending} approveAll={data.approve_all} busy={busy} onApproveAll={() => approveAll(data.approve_all)}
          onDecide={onDecide} />
        <LeaveList data={data} act={act} busy={busy} address={address}
          onPerson={(staff) => set({ staff })}
          onDecide={onDecide} />
        <Balances balances={data.balances} />
        {data.leave_types ? <LeaveTypes types={data.leave_types} act={act} busy={busy} /> : null}
        {data.holidays ? <Holidays holidays={data.holidays} act={act} busy={busy} /> : null}
      </div>
      {modal}
    </div>
  );
}
