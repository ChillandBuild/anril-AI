"use client";
import { useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import useSWR from "swr";
import { toast } from "sonner";
import { Plus } from "lucide-react";
import { SwitchPill } from "@/components/ui/controls";
import { BTN_PRIMARY, ConfirmSheet, Notice, errorText } from "@/app/dashboard/bookings/bookingsUi";
import { journeysApi, type Journey } from "@/lib/journeysApi";
import { cn } from "@/lib/utils";
import { useJourneyAccess } from "./access";
import { DailyLimitLine } from "./DailyLimitLine";
import { ReadyMade } from "./ReadyMade";
import { Tabs } from "@/components/agents/collectionUi";
import { TRIGGER_SHORT, priorityBadge } from "./journeysLogic";

type Tab = "on" | "off" | "ready";

/** Journeys: messages that go out by themselves, step by step, after something happens (a visit, an order, a birthday...). */
export default function JourneysPage() {
  const router = useRouter();
  const { loading, canView, canManage } = useJourneyAccess();
  const { data, error, isLoading, mutate } = useSWR(canView ? "journeys/list" : null, journeysApi.list, { revalidateOnFocus: false });
  const [tab, setTab] = useState<Tab | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [confirmOff, setConfirmOff] = useState<Journey | null>(null);

  const journeys = useMemo(() => data ?? [], [data]);
  const on = journeys.filter((j) => j.enabled);
  const off = journeys.filter((j) => !j.enabled);
  // With nothing switched on yet, open on Off (or Ready-made when there are none at all).
  const shown: Tab = tab ?? (on.length ? "on" : off.length ? "off" : "ready");
  const rows = shown === "on" ? on : off;

  async function switchTo(j: Journey, next: boolean) {
    setBusyId(j.id);
    try {
      await journeysApi.setEnabled(j.id, next);
      await mutate();
      toast.success(next ? `${j.name} is on` : `${j.name} is off`);
    } catch (e) {
      toast.error(errorText(e, "Could not change that. Try again."));
    } finally {
      setBusyId(null);
      setConfirmOff(null);
    }
  }

  function onToggle(j: Journey, next: boolean) {
    if (!next && (j.in_it_now ?? 0) > 0) setConfirmOff(j);
    else void switchTo(j, next);
  }

  if (!loading && !canView) {
    return (
      <div className="p-4 sm:p-6">
        <Notice>You don&apos;t have access to Journeys. Ask the owner to give your role Journeys in Roles.</Notice>
      </div>
    );
  }

  return (
    <div className="mx-auto flex w-full max-w-5xl flex-col gap-4 p-4 sm:p-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <p className="max-w-2xl text-sm text-ink-secondary">
          Messages that go out by themselves after something happens, like a visit, an order or a birthday, one step after another.
          Nothing goes out until you switch a journey on.
        </p>
        {canManage ? (
          <Link href="/dashboard/journeys/new" className={BTN_PRIMARY}>
            <Plus className="h-4 w-4" aria-hidden /> New journey
          </Link>
        ) : null}
      </div>

      <DailyLimitLine canManage={canManage} />

      {error ? <Notice tone="red">{errorText(error, "Could not load journeys. Try again.")}</Notice> : null}

      <Tabs<Tab>
        label="Journeys"
        tabs={[{ id: "on", label: `On (${on.length})` }, { id: "off", label: `Off (${off.length})` }, { id: "ready", label: "Ready-made" }]}
        active={shown}
        onChange={setTab}
      >
        {(id: Tab) => (
          <div className="pt-4">
          {id === "ready" ? (
          <ReadyMade canManage={canManage} />
        ) : isLoading || loading ? (
          <p className="text-sm text-ink-muted">Loading…</p>
        ) : rows.length === 0 ? (
          <div className="flex flex-col gap-3">
            <Notice>{id === "on" ? "No journey is switched on." : "No journeys are switched off."}</Notice>
            {journeys.length === 0 ? <ReadyMade canManage={canManage} /> : null}
          </div>
        ) : (
          <div className="overflow-x-auto rounded-xl border border-[#e2e8f0] bg-white">
            <table className="w-full min-w-[560px] text-left text-sm">
              <thead className="bg-[#f8fafc] text-xs font-bold text-ink-muted">
                <tr>
                  <th className="px-4 py-2">Journey</th>
                  <th className="px-4 py-2">Starts when</th>
                  <th className="px-4 py-2">Steps</th>
                  <th className="px-4 py-2">In it now</th>
                  <th className="px-4 py-2 text-right">On</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((j) => (
                  <tr
                    key={j.id}
                    className="cursor-pointer border-t border-[#e2e8f0] hover:bg-[#f8fafc]"
                    onClick={() => router.push(`/dashboard/journeys/${j.id}`)}
                  >
                    <td className="px-4 py-3 font-bold text-ink">
                      <Link href={`/dashboard/journeys/${j.id}`} onClick={(e) => e.stopPropagation()} className="hover:underline">{j.name}</Link>
                      {priorityBadge(j.priority) ? (
                        <span className={cn("ml-2 whitespace-nowrap rounded px-1.5 py-0.5 text-[11px] font-bold",
                          j.priority === "high" ? "bg-amber-100 text-amber-900" : "bg-[#e2e8f0] text-ink-secondary")}>
                          {priorityBadge(j.priority)}
                        </span>
                      ) : null}
                    </td>
                    <td className="px-4 py-3 text-ink-secondary">{TRIGGER_SHORT[j.trigger] ?? j.trigger}</td>
                    <td className="px-4 py-3 text-ink-secondary">{j.steps.length}</td>
                    <td className="px-4 py-3 text-ink-secondary">{j.in_it_now ?? 0}</td>
                    <td className="px-4 py-3 text-right" onClick={(e) => e.stopPropagation()}>
                      <SwitchPill
                        on={j.enabled}
                        disabled={!canManage || busyId === j.id}
                        loading={busyId === j.id}
                        onChange={(next) => onToggle(j, next)}
                        aria-label={`${j.name} on or off`}
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          )}
          </div>
        )}
      </Tabs>

      {confirmOff ? (
        <ConfirmSheet
          title={`Switch off ${confirmOff.name}?`}
          body={`${confirmOff.in_it_now} ${confirmOff.in_it_now === 1 ? "customer is" : "customers are"} in it. They will stop getting its next steps.`}
          confirmLabel="Switch off"
          tone="danger"
          busy={busyId === confirmOff.id}
          onConfirm={() => void switchTo(confirmOff, false)}
          onClose={() => setConfirmOff(null)}
        />
      ) : null}
    </div>
  );
}
