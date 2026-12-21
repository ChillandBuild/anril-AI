"use client";

import { Pagination, usePagedList } from "@/components/ui/Pagination";
import { cn } from "@/lib/utils";
import { useAct } from "../context";
import { useAsk } from "../forms";
import { Badge, Card, Empty, SelfieButton } from "../parts";
import type { Mark, TodayData } from "./types";

const COLOUR: Record<string, string> = {
  Present: "good", Late: "late", "Left early": "late", "Outside office": "bad", Rejected: "bad", Field: "leave", "Off-day work": "offwork",
};

/** Every check-in and check-out of the day. A list, not a table: on a phone Approve and Reject must be in view. */
export function Marks({ data, reload }: { data: TodayData; reload: () => Promise<void> }) {
  const { page, setPage, pageItems, total } = usePagedList(data.marks, `${data.day}|${data.show}|${data.team}`);
  const { act, busy } = useAct(reload);
  const { ask, modal } = useAsk(busy !== null);

  const decide = (mark: Mark, d: "approved" | "rejected") =>
    act("review", { id: mark.id, d }, { done: d === "approved" ? "Approved." : "Rejected.", key: `${d}-${mark.id}` });
  const reject = (mark: Mark) => ask({
    title: `Reject this ${kind(mark)}?`,
    description: `${mark.name}, ${mark.time}. It will not count for the day. You can't undo this here.`,
    confirm: "Reject",
    tone: "danger",
    wait: true,
    working: "Rejecting",
    run: () => decide(mark, "rejected"),
  });

  return (
    <Card title={data.show === "review" ? "Marks that need review" : "Every mark"}>
      {total ? (
        <>
          <ul className="divide-y divide-border-subtle">
            {pageItems.map((m) => (
              <li key={m.id} className={cn("-mx-2 rounded-lg px-2", m.review === "needs_review" && "bg-amber-50", m.review === "rejected" && "bg-red-50")}>
                <Row mark={m} busy={busy} onApprove={() => void decide(m, "approved")} onReject={() => reject(m)} />
              </li>
            ))}
          </ul>
          <Pagination page={page} total={total} onPageChange={setPage} noun="marks" />
        </>
      ) : <Empty>{data.show === "review" ? "Nothing to review." : "No marks yet. Staff send \"Hi\" to the attendance WhatsApp number."}</Empty>}
      {modal}
    </Card>
  );
}

const kind = (m: Mark) => (m.in ? "check-in" : "check-out");

function Row({ mark: m, busy, onApprove, onReject }: { mark: Mark; busy: string | null; onApprove: () => void; onReject: () => void }) {
  const what = `${m.name}, ${kind(m)} ${m.time}`;
  return (
    <div className="grid grid-cols-[3.5rem_minmax(0,1fr)] gap-x-3 gap-y-2 py-3 text-sm md:grid-cols-[3.5rem_minmax(0,1.2fr)_minmax(0,1.4fr)_minmax(0,1.4fr)_11rem]">
      <div className="row-span-3 text-xs text-ink-muted md:row-span-1">
        {m.selfie === "yes" ? <SelfieButton id={m.id} what={what} /> : m.selfie === "deleted" ? "Deleted (old)" : "No selfie"}
      </div>
      <div>
        <b className="text-ink">{m.name}</b> <span className="text-xs text-ink-muted">{m.office}</span>
        <div className="mt-1 flex flex-wrap items-center gap-2">{m.in ? "In" : "Out"} {m.time} <Badge kind={COLOUR[m.status]}>{m.status}</Badge></div>
      </div>
      <div className="col-start-2 md:col-start-auto">
        <Place map={m.map} distance={m.distance} of={what} /> <span className="text-xs text-ink-muted">{m.gps}</span>
        <div className="mt-1 text-xs text-ink-muted">
          Office internet: {m.wifi === "Not office" ? <b className="text-danger">No</b> : m.wifi ? "Yes" : "–"}{m.qr ? " · QR ✓" : ""}
        </div>
      </div>
      <div className="col-start-2 text-ink-secondary empty:hidden md:col-start-auto md:empty:block">{m.flags}</div>
      <div className="col-start-2 empty:hidden md:col-start-auto">
        {m.can_review ? (
          <div className="flex gap-2">
            <button type="button" className="btn-primary min-h-10" disabled={busy !== null} onClick={onApprove} aria-label={`Approve ${what}`}>
              {busy === `approved-${m.id}` ? "Saving" : "Approve"}
            </button>
            <button type="button" className="btn-ghost min-h-10" disabled={busy !== null} onClick={onReject} aria-label={`Reject ${what}`}>Reject</button>
          </div>
        ) : m.reviewed ? (
          <span className="block text-xs text-ink-muted first-letter:uppercase">{m.reviewed}</span>
        ) : m.review === "needs_review" ? <Badge kind="wait">Needs review</Badge> : null}
      </div>
    </div>
  );
}

/** "Map 40 m", or "No location". of: whose, for a screen reader. */
export function Place({ map, distance, of }: { map: string | null; distance: string; of: string }) {
  if (!map) return <span className="text-ink-muted">No location</span>;
  return (
    <>
      <a href={map} target="_blank" rel="noopener noreferrer" aria-label={`Map: ${of}`} className="font-semibold text-primary underline">Map</a>{" "}
      <span className="text-xs text-ink-muted">{distance}</span>
    </>
  );
}
