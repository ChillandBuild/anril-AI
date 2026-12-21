"use client";

import { Suspense, useCallback, useState } from "react";
import { toast } from "sonner";
import { Pagination, usePagedList } from "@/components/ui/Pagination";
import { useAttendance, useAct, useScreen } from "../context";
import { PickPeriod, TeamSelect, useFilters } from "../filters";
import { busyLabel, TextField, useAsk } from "../forms";
import { Card, days, Empty, NotYet } from "../parts";
import { RosterExcel } from "./RosterExcel";
import { cellKey, RosterGrid, type Pick, type RosterDay, type RosterPerson, type RosterShift } from "./RosterGrid";
import { useLeaveGuard } from "./useLeaveGuard";

/** views.roster = backend roster.view */
/** Unsaved cells by week ({ "2026-12-21": { c_<staff id>_<day>: value } }), kept across pages, teams, offices and weeks: the
 * address can change the week without asking (the browser's Back), and roster.save reads only the cells of the week it is sent. */
type Changes = Record<string, Record<string, string>>;

const without = (changes: Changes, week: string): Changes => Object.fromEntries(Object.entries(changes).filter(([w]) => w !== week));

interface RosterData {
  week: string;
  to: string;
  title: string;
  last_week: string;
  next_week: string;
  days: RosterDay[];
  people: RosterPerson[];
  shifts: RosterShift[];
  teams: string[];
  totals: { people: number; of: number; set: number };
  can_set: boolean;
  own_branch_only: boolean;
}

export default function RosterPage() {
  return (
    <Suspense fallback={<NotYet error={null} onRetry={() => undefined} />}>
      <Roster />
    </Suspense>
  );
}

function Roster() {
  const { me, office } = useAttendance();
  const { get, set } = useFilters();
  const week = get("week");
  const team = get("team");
  const { data, error, loading, reload } = useScreen<RosterData>("roster", { week, team });
  const { act, busy } = useAct(reload);
  const { ask, modal } = useAsk();
  const [changes, setChanges] = useState<Changes>({});
  const [search, setSearch] = useState("");
  const dirty = Object.values(changes).reduce((sum, cells) => sum + Object.keys(cells).length, 0);
  const shownWeek = data?.week ?? "";

  const askToLeave = useCallback(
    (go: () => void) => ask({ title: "Leave without saving?", description: `${days(dirty)} you changed are not saved yet. They will be lost.`,
      confirm: "Leave without saving", tone: "danger", run: go }),
    [ask, dirty],
  );
  useLeaveGuard(dirty > 0, askToLeave);

  const pick: Pick = useCallback((person, cell, value) => {
    setChanges((now) => {
      const cells = { ...now[shownWeek] };
      if (value === cell.value) delete cells[cellKey(person.id, cell.day)];
      else cells[cellKey(person.id, cell.day)] = value;
      return Object.keys(cells).length ? { ...now, [shownWeek]: cells } : without(now, shownWeek);
    });
  }, [shownWeek]);

  const looking = search.trim().toLowerCase();
  const shown = (data?.people ?? []).filter((p) => !looking || p.name.toLowerCase().includes(looking) || p.phone.includes(looking));
  const paged = usePagedList(shown, `${data?.week}|${team}|${office}|${looking}`);

  if (!data || error) return <NotYet error={error} onRetry={() => void reload()} />;

  const goWeek = (to: string) => set({ week: to });

  // One week at a time, as the server saves them; a refused week and the ones after it stay unsaved.
  const save = async () => {
    let changed = 0;
    for (const [monday, cells] of Object.entries(changes)) {
      const done = await act<{ changed: number }>("roster-save", { week: monday, ...cells });
      if (!done) return;
      changed += done.changed;
      setChanges((now) => without(now, monday));
    }
    toast.success(`Saved. ${days(changed)} changed.`);
  };
  const weeks = Object.keys(changes).length;
  const elsewhere = weeks === 0 || (weeks === 1 && changes[data.week]) ? "" : weeks === 1 ? "in another week" : `in ${weeks} weeks`;

  // The server copies the office picked at the top; a branch manager always has their own.
  const picked = me.offices.find((o) => o.id === office)?.name ?? "the office picked at the top";
  const whose = data.own_branch_only ? "all your branch's staff" : office === null ? "all staff of all offices" : `all staff of ${picked}`;
  const copy = () => ask({
    title: "Copy last week?",
    description: `Every day of ${data.title} becomes the same as the week before, for ${whose} (not only the ones shown). Days set`
      + " here this week are replaced. A day left usual last week becomes usual.",
    confirm: "Copy last week",
    run: async () => {
      const done = await act<{ changed: number }>("roster-copy", { week: data.week });
      if (done) toast.success(`Copied. ${days(done.changed)} changed.`);
    },
  });

  const working = loading || busy !== null;
  return (
    <div className="space-y-4">
      <Card
        title={`Weekly roster · ${data.title}`}
        note={<>For rotating shifts. Each day: the person&apos;s usual shift and weekly off, a shift picked here, or Off. A day set here wins
          over their usual shift and weekly off: late, hours, overtime, surprise checks, reminders, summaries and off-day pay follow it.
          Staff see their week on WhatsApp (Menu → My week &amp; holidays). Changes are in the change log.
          {data.own_branch_only ? " You see and set your own branch only." : ""}</>}
      >
        <div className="flex flex-wrap items-end gap-3">
          <div className="flex gap-2">
            <button type="button" className="btn-secondary min-h-10" onClick={() => goWeek(data.last_week)}>‹ Last week</button>
            <button type="button" className="btn-secondary min-h-10" onClick={() => goWeek(data.next_week)}>Next week ›</button>
          </div>
          <PickPeriod type="date" label="Week of" value={data.week} onPick={goWeek} />
          <TeamSelect teams={data.teams} value={team} onChange={(t) => set({ team: t })} />
          <TextField label="Find a person" box="w-52" type="search" value={search} placeholder="Name or phone" onChange={setSearch} />
        </div>
      </Card>

      <Card
        title={`${data.totals.people} of ${data.totals.of} people`}
        note={`${days(data.totals.set)} set here this week.`}
      >
        {shown.length ? (
          <div aria-busy={loading}>
            <RosterGrid days={data.days} people={paged.pageItems} shifts={data.shifts} changes={changes[data.week] ?? {}}
              canSet={data.can_set} disabled={working} onPick={pick} />
            <Pagination page={paged.page} total={paged.total} pageSize={paged.pageSize} onPageChange={paged.setPage} noun="people" />
          </div>
        ) : (
          <Empty>{data.totals.of ? "Nobody matches." : "No staff yet."}</Empty>
        )}
        {data.can_set && data.people.length ? (
          <SaveBar dirty={dirty} elsewhere={elsewhere} busy={busy} disabled={working} onSave={() => void save()}
            onUndo={() => ask({ title: "Undo your changes?", description: `${days(dirty)} you changed go back to what is saved.`,
              confirm: "Undo changes", tone: "danger", run: () => setChanges({}) })} />
        ) : null}
      </Card>

      {data.can_set && data.totals.of ? (
        <RosterExcel week={data.week} dirty={dirty > 0} busy={working} onCopy={copy} onDone={reload} />
      ) : null}
      {modal}
    </div>
  );
}

function SaveBar({ dirty, elsewhere, busy, disabled, onSave, onUndo }: {
  dirty: number;
  /** "" = the unsaved days are all in the week shown; else where they are ("in 2 weeks"). */
  elsewhere: string;
  busy: string | null;
  disabled: boolean;
  onSave: () => void;
  onUndo: () => void;
}) {
  return (
    // stays in sight at the bottom of the screen while the grid scrolls
    <div className={"sticky bottom-0 z-[2] -mx-4 mt-2 flex flex-wrap items-center justify-end gap-2 border-t border-border bg-surface px-4 py-3"
      + " sm:-mx-5 sm:px-5"}>
      <span className="mr-auto text-sm font-semibold text-ink" role="status">
        {dirty ? `${days(dirty)} not saved${elsewhere ? `, ${elsewhere}` : ""}` : "No changes yet"}
      </span>
      {dirty ? <button type="button" className="btn-ghost min-h-10" disabled={disabled} onClick={onUndo}>Undo changes</button> : null}
      <button type="button" className="btn-primary min-h-10" disabled={!dirty || disabled} onClick={onSave}>
        {busyLabel(busy, "roster-save", elsewhere ? "Save all weeks" : "Save the week", "Saving…")}
      </button>
    </div>
  );
}
