"use client";

import { Suspense, useEffect, useRef } from "react";
import { Select } from "@/components/ui/Select";
import { useScreen } from "../context";
import { options } from "../forms";
import { Card, Empty, Field, NotYet } from "../parts";
import { DateInput, Updating, useFilters } from "../filters";
import { DayDetail } from "./DayDetail";
import { MonthGrid } from "./MonthGrid";
import type { CalendarData } from "./types";

export default function CalendarPage() {
  return <Suspense><Calendar /></Suspense>;
}

function Calendar() {
  const { get, set } = useFilters();
  const { data, error, loading, reload } = useScreen<CalendarData>("calendar", { staff: get("staff"), month: get("month"), day: get("day") });
  const detail = useRef<HTMLDivElement>(null);
  const day = data?.day;
  useEffect(() => {
    if (day) detail.current?.scrollIntoView?.({ block: "nearest" }); // on a phone the details are below the month
  }, [day]);
  if (!data) return <NotYet error={error} onRetry={reload} />;

  const { people, staff, grid } = data;
  if (!staff || !grid) return <Card><Empty>No staff yet. Add them on the Staff &amp; shifts page.</Empty></Card>;
  const toMonth = (month: string) => set({ month, day: null }); // a picked day would keep its own month
  return (
    <>
      <Card>
        <div className="flex flex-wrap items-end gap-3">
          <Field label="Person" className="w-full sm:w-72">
            <Select
              aria-label="Person"
              value={String(staff)}
              onChange={(value) => set({ staff: value })}
              options={options(people)}
            />
          </Field>
          <DateInput label="Month" type="month" value={data.month} onPick={toMonth} />
          <Updating loading={loading} error={error} onRetry={reload} />
        </div>
      </Card>
      <div className="grid items-start gap-4 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <MonthGrid grid={grid} picked={data.day} onMonth={toMonth} onDay={(picked) => set({ day: picked })} />
        <div ref={detail} className="scroll-mb-24 scroll-mt-20">
          <DayDetail detail={data.detail} who={people.find((p) => p.value === staff)?.label ?? ""} />
        </div>
      </div>
    </>
  );
}
