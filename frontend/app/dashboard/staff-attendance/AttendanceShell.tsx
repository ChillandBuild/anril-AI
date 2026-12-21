"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Select } from "@/components/ui/Select";
import { attendance, type AttendanceMe } from "@/lib/staffAttendance";
import { cn } from "@/lib/utils";
import { AttendanceContext, textOf } from "./context";
import { Card, NotYet } from "./parts";
import { isBare, ROOT, tabsFor } from "./tabs";

const OFFICE_KEY = "staff_attendance_office";

function savedOffice(): number | null {
  try {
    return Number(sessionStorage.getItem(OFFICE_KEY)) || null;
  } catch {
    return null; // storage is blocked: all offices
  }
}

function keepOffice(value: string | null) {
  try {
    if (value) sessionStorage.setItem(OFFICE_KEY, value);
    else sessionStorage.removeItem(OFFICE_KEY);
  } catch {
    /* only this visit then */
  }
}

/** Staff Attendance: who is signed in there, the office picker and the tab row. Each screen is a page below this one. */
export function AttendanceShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const [me, setMe] = useState<AttendanceMe | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [office, setOffice] = useState<number | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const mine = await attendance.me(savedOffice());
      setOffice(mine.office); // the server drops an office that is gone or not theirs
      setMe(mine);
    } catch (e) {
      setError(textOf(e, "Could not open Staff Attendance."));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  // After a change: the screen stays as it is if this fails (the server checks every request anyway).
  const refresh = useCallback(async () => {
    try {
      const asked = savedOffice();
      const mine = await attendance.me(asked);
      // an office that was removed (or is no longer theirs) must not stay picked: the screens would ask for it
      const known = (id: number | null) => id === null || mine.offices.some((o) => o.id === id);
      if (!known(asked)) keepOffice(null);
      setOffice((now) => (known(now) ? now : null));
      setMe(mine);
    } catch {
      /* the next page load asks again */
    }
  }, []);

  const pick = (value: string) => {
    keepOffice(value);
    setOffice(Number(value) || null);
  };

  const shared = useMemo(
    () => (me ? { me, office, can: (right: string) => me.can.includes(right), refresh } : null),
    [me, office, refresh],
  );
  if (!me || !shared) return <NotYet error={error} onRetry={() => void load()} />;

  const tabs = tabsFor(me.can);
  const here = tabs.find((t) => (t.path ? pathname.startsWith(ROOT + t.path) : pathname === ROOT));
  const bare = isBare(pathname);
  return (
    <AttendanceContext.Provider value={shared}>
      <div className="space-y-4 pb-12">
        {bare ? null : (
          <div className="flex flex-wrap items-center gap-3 print:hidden">
            <TabRow tabs={tabs} current={here?.path} />
            {me.role !== "branch_manager" && me.offices.length > 1 ? (
              <Select
                aria-label="Office"
                size="sm"
                className="w-44"
                value={office ? String(office) : ""}
                onChange={pick}
                options={[{ value: "", label: "All offices" }, ...me.offices.map((o) => ({ value: String(o.id), label: o.name }))]}
              />
            ) : null}
          </div>
        )}
        {bare || here || pathname.startsWith(`${ROOT}/print`) ? children : <Card><p className="text-sm text-ink">You do not have access to this page.</p></Card>}
      </div>
    </AttendanceContext.Provider>
  );
}

function TabRow({ tabs, current }: { tabs: { path: string; label: string }[]; current?: string }) {
  const active = useRef<HTMLAnchorElement>(null);
  useEffect(() => {
    active.current?.scrollIntoView?.({ block: "nearest", inline: "center" }); // on a phone the row scrolls sideways
  }, [current]);
  return (
    <nav aria-label="Staff Attendance" className="flex min-w-0 flex-1 gap-1 overflow-x-auto rounded-card bg-surface p-1.5 shadow-card ring-1 ring-[#c4c7c7]/15">
      {tabs.map((t) => (
        <Link
          key={t.path}
          ref={t.path === current ? active : undefined}
          href={ROOT + t.path}
          aria-current={t.path === current ? "page" : undefined}
          className={cn("inline-flex min-h-10 items-center whitespace-nowrap rounded-xl px-3 text-sm font-semibold",
            t.path === current ? "bg-primary text-white" : "text-ink-muted hover:bg-surface-mid hover:text-ink")}
        >
          {t.label}
        </Link>
      ))}
    </nav>
  );
}
