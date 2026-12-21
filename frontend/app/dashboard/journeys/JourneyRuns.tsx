"use client";
import { useState } from "react";
import Link from "next/link";
import useSWR from "swr";
import { toast } from "sonner";
import { ConfirmSheet, Notice, errorText } from "@/app/dashboard/bookings/bookingsUi";
import { journeysApi, type JourneyRun } from "@/lib/journeysApi";
import { formatSentIst } from "../leads/leadReplyLogic";
import { historyText, nextStepText, waitingReason } from "./journeysLogic";

/** Who is in this journey (newest first), where each one is, and each step's history. */
export function JourneyRuns({ journeyId, steps, version, canManage }: { journeyId: string; steps: number; version?: number; canManage: boolean }) {
  const { data, error, mutate } = useSWR(["journeys/runs", journeyId], () => journeysApi.runs(journeyId), { revalidateOnFocus: false });
  const [open, setOpen] = useState<string | null>(null);
  const [stopping, setStopping] = useState<JourneyRun | null>(null);
  const [busy, setBusy] = useState(false);

  async function stop(r: JourneyRun) {
    setBusy(true);
    try {
      await journeysApi.stopRun(r.id);
      await mutate();
      toast.success("Stopped for this customer");
    } catch (e) {
      toast.error(errorText(e, "Could not stop it. Try again."));
    } finally {
      setBusy(false);
      setStopping(null);
    }
  }

  if (error) return <Notice tone="red">{errorText(error, "Could not load who's in it.")}</Notice>;
  if (!data) return <p className="text-sm text-ink-muted">Loading…</p>;
  if (!data.length) return <Notice>No one has been in this journey yet.</Notice>;

  return (
    <>
      <ul className="divide-y divide-[#e2e8f0] rounded-xl border border-[#e2e8f0] bg-white">
        {data.map((r) => {
          const name = r.test ? "Test" : r.lead_name || "Customer";
          const why = waitingReason(r);
          return (
            <li key={r.id} className="px-4 py-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="min-w-0">
                  <p className="text-sm font-bold text-ink">
                    {r.lead_id ? <Link href={`/dashboard/conversations?lead=${r.lead_id}`} className="hover:underline">{name}</Link> : name}
                    {r.test ? <span className="ml-2 rounded bg-amber-100 px-1.5 py-0.5 text-[11px] font-bold text-amber-900">Test</span> : null}
                  </p>
                  <p className="text-[13px] text-ink-secondary">{nextStepText({
                    status: r.status, stop_words: r.stop_words, hold_until: r.hold_until, next_at: r.next_at, finished_at: null,
                    step: (r.next_index ?? 0) + 1,
                    // A run keeps the steps it started with; an older version may have had more or fewer.
                    steps: version !== undefined && r.journey_version === version ? steps : 0,
                  })}</p>
                  {why ? <p className="text-[13px] text-ink-muted">{why}</p> : null}
                </div>
                <div className="flex items-center gap-3">
                  {r.history.length ? (
                    <button type="button" className="text-xs font-bold text-primary hover:underline" aria-expanded={open === r.id}
                      onClick={() => setOpen(open === r.id ? null : r.id)}>
                      {open === r.id ? "Hide steps" : "Steps"}
                    </button>
                  ) : null}
                  {canManage && r.status === "running" ? (
                    <button type="button" className="text-xs font-bold text-rose-700 hover:underline" onClick={() => setStopping(r)}>
                      Stop for this customer
                    </button>
                  ) : null}
                </div>
              </div>
              {open === r.id ? (
                <ul className="mt-2 flex flex-col gap-1 border-l-2 border-[#e2e8f0] pl-3 text-[13px] text-ink-secondary">
                  {r.history.map((h) => (
                    <li key={`${h.step_index}-${h.created_at}`}>{historyText(h)} · {formatSentIst(h.created_at)}</li>
                  ))}
                </ul>
              ) : null}
            </li>
          );
        })}
      </ul>
      {stopping ? (
        <ConfirmSheet
          title="Stop this journey for this customer?"
          body="They won't get its next steps. Other customers keep going."
          confirmLabel="Stop"
          tone="danger"
          busy={busy}
          onConfirm={() => void stop(stopping)}
          onClose={() => setStopping(null)}
        />
      ) : null}
    </>
  );
}
