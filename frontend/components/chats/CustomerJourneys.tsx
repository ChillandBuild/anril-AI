"use client";
import { useState } from "react";
import Link from "next/link";
import useSWR from "swr";
import { Route } from "lucide-react";
import { toast } from "sonner";
import { errorText } from "@/app/dashboard/bookings/bookingsUi";
import { useJourneyAccess } from "@/app/dashboard/journeys/access";
import { nextStepText } from "@/app/dashboard/journeys/journeysLogic";
import { journeysApi, type LeadJourney } from "@/lib/journeysApi";

/** Customer panel: the journeys this customer is in (or was in lately), with a Stop for running ones. */
export function CustomerJourneys({ leadId, leadName }: { leadId: string; leadName?: string | null }) {
  const { canView, canManage } = useJourneyAccess();
  const { data, error, mutate } = useSWR(canView ? ["journeys/for-lead", leadId] : null, () => journeysApi.forLead(leadId), {
    revalidateOnFocus: false,
  });
  const [confirm, setConfirm] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // Hidden until there is something to show: most customers are never in a journey.
  if (!canView || error || !data?.length) return null;
  const who = leadName?.trim() || "this customer";

  async function stop(r: LeadJourney) {
    setBusy(true);
    try {
      await journeysApi.stopRun(r.run_id);
      await mutate();
      toast.success(`${r.journey_name ?? "Journey"} stopped for ${who}`);
    } catch (e) {
      toast.error(errorText(e, "Could not stop it. Try again."));
    } finally {
      setBusy(false);
      setConfirm(null);
    }
  }

  return (
    <div className="space-y-2">
      <div className="flex items-center gap-1.5">
        <span className="text-on-surface-muted"><Route size={12} /></span>
        <p className="font-label text-[10px] font-semibold text-on-surface-muted uppercase tracking-wider">Journeys</p>
      </div>
      <ul className="space-y-1.5">
        {data.map((r) => (
          <li key={r.run_id} className="rounded-lg border border-surface-mid bg-white p-2">
            <Link href={`/dashboard/journeys/${r.journey_id}`} className="block truncate font-label text-xs font-semibold text-on-surface hover:underline">
              {r.journey_name ?? "Journey"}
            </Link>
            <p className="font-body text-[11px] text-on-surface-muted">{nextStepText(r)}</p>
            {canManage && r.status === "running" ? (
              confirm === r.run_id ? (
                <div className="mt-1.5 flex items-center gap-2">
                  <span className="font-body text-[11px] text-on-surface">Stop its next steps?</span>
                  <button type="button" disabled={busy} onClick={() => void stop(r)}
                    className="font-label text-[11px] font-bold text-rose-700 hover:underline disabled:opacity-50">
                    {busy ? "Stopping…" : "Yes, stop"}
                  </button>
                  <button type="button" disabled={busy} onClick={() => setConfirm(null)}
                    className="font-label text-[11px] font-semibold text-on-surface-muted hover:underline">
                    No
                  </button>
                </div>
              ) : (
                <button type="button" onClick={() => setConfirm(r.run_id)}
                  className="mt-1 font-label text-[11px] font-bold text-rose-700 hover:underline">
                  Stop for {who}
                </button>
              )
            ) : null}
          </li>
        ))}
      </ul>
    </div>
  );
}
