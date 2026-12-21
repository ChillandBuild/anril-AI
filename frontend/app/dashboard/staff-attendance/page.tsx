"use client";

import Link from "next/link";
import { Suspense, useEffect } from "react";
import { SegmentedControl } from "@/components/ui/SegmentedControl";
import { useAttendance, useScreen } from "./context";
import { Card, NotYet } from "./parts";
import { ROOT } from "./tabs";
import { Downloads } from "./today/Downloads";
import { DateInput, TeamSelect, Updating, useFilters } from "./filters";
import { Alerts, Counts } from "./today/Head";
import { Marks } from "./today/Marks";
import { PeopleNow } from "./today/PeopleNow";
import { SurpriseChecks } from "./today/SurpriseChecks";
import type { TodayData } from "./today/types";

export default function TodayPage() {
  return <Suspense><Today /></Suspense>;
}

/** Runs `reload` every minute, only while somebody can see the page, and when they come back to it. */
function useFreshWhileVisible(reload: () => Promise<void>) {
  useEffect(() => {
    const refresh = () => {
      if (document.visibilityState === "visible") void reload();
    };
    const timer = setInterval(refresh, 60_000);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [reload]);
}

function Today() {
  const { can } = useAttendance();
  const { get, set } = useFilters();
  const { data, error, loading, reload } = useScreen<TodayData>("today", { from: get("from"), show: get("show"), team: get("team") });
  useFreshWhileVisible(reload);
  if (!data) return <NotYet error={error} onRetry={reload} />;

  return (
    <>
      <Card>
        <div className="flex flex-wrap items-end gap-3">
          <DateInput label="Day" value={get("from") || data.day} onPick={(from) => set({ from })} />
          <div className="text-sm">
            <span id="show-label" className="mb-1 block font-semibold text-ink">Show</span>
            <SegmentedControl
              aria-labelledby="show-label"
              value={get("show") === "review" ? "review" : "all"}
              onChange={(show) => set({ show: show === "review" ? show : null })}
              options={[{ value: "all", label: "All" }, { value: "review", label: "Needs review" }]}
            />
          </div>
          <TeamSelect teams={data.teams} value={get("team")} onChange={(team) => set({ team })} />
          {data.waiting && can("leave") ? (
            <Link href={`${ROOT}/leave`} className="btn-secondary min-h-10">{data.waiting} leave / request{data.waiting > 1 ? "s" : ""} waiting</Link>
          ) : null}
          <Updating loading={loading} error={error} onRetry={reload} />
        </div>
      </Card>
      <Counts counts={data.counts} onReview={() => set({ show: "review" })} />
      <Alerts alerts={data.alerts} day={data.day} />
      <PeopleNow data={data} />
      <Marks data={data} reload={reload} />
      {data.surprise.on || data.surprise.list.length ? <SurpriseChecks data={data} /> : null}
      {data.files.length ? <Downloads key={`${data.day}|${data.team}`} data={data} /> : null}
      {can("salary") ? (
        <Card title="Salary (Owner and HR only)" note="The month's salary table, the Excel file, “Send to my WhatsApp” and finalising a month are on the Salary page.">
          <Link href={`${ROOT}/salary?month=${data.day.slice(0, 7)}`} className="btn-secondary min-h-10">Open the Salary page</Link>
        </Card>
      ) : null}
    </>
  );
}
