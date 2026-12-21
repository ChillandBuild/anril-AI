"use client";

import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { attendance, type AttendanceMe, type Form, type Query } from "@/lib/staffAttendance";

interface Shared {
  me: AttendanceMe;
  /** The office an Owner / HR picked at the top; null = all. */
  office: number | null;
  can: (right: string) => boolean;
  /** Ask again who I am: a change (a feature switched off, a role) can change the tabs and rights. */
  refresh: () => Promise<void>;
}

export const AttendanceContext = createContext<Shared | null>(null);

export function useAttendance(): Shared {
  const shared = useContext(AttendanceContext);
  if (!shared) throw new Error("useAttendance is only for screens inside Staff Attendance");
  return shared;
}

/** apiFetch stopped waiting (its own words, lib/api.ts): the server may still have finished the change. */
const timedOut = (e: unknown) => e instanceof Error && e.message.includes("timed out");

/** The server's reason for a refusal, else the fallback. */
export const textOf = (e: unknown, fallback: string) => (e instanceof Error && e.message ? e.message : fallback);

/** What one screen shows. The old data stays on screen while new data loads; a late answer to an old filter is dropped. */
export function useScreen<T>(name: string, query: Query = {}) {
  const { office } = useAttendance();
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const latest = useRef(0);
  const asked = JSON.stringify({ office, ...query });

  const reload = useCallback(async () => {
    const mine = ++latest.current;
    setLoading(true);
    try {
      const answer = await attendance.page<T>(name, JSON.parse(asked) as Query);
      if (mine !== latest.current) return;
      setData(answer);
      setError(null);
    } catch (e) {
      if (mine === latest.current) setError(textOf(e, "Could not load this page."));
    } finally {
      if (mine === latest.current) setLoading(false);
    }
  }, [name, asked]);

  useEffect(() => {
    void reload();
    const counter = latest;
    return () => {
      counter.current++;
    };
  }, [reload]);

  return { data, error, loading, reload };
}

/** Make a change: act("leave-decide", {id, d: "approved"}, {done: "Approved."}). → the answer, or null when it was refused (the
 * reason is shown). One at a time: `busy` holds the key of the running one, for its button. */
export function useAct(reload?: () => Promise<void> | void) {
  const { office, refresh } = useAttendance();
  const [busy, setBusy] = useState<string | null>(null);
  const running = useRef(false);

  const act = useCallback(
    async <T = unknown,>(name: string, form: Form = {}, opts: { done?: string; key?: string } = {}) => {
      if (running.current) return null;
      running.current = true;
      setBusy(opts.key ?? name);
      try {
        const answer = await attendance.act<T>(name, form, office);
        if (opts.done) toast.success(opts.done);
        await Promise.all([reload?.(), refresh()]);
        return answer;
      } catch (e) {
        toast.error(textOf(e, "That did not work. Please try again."));
        // the server may have finished after we stopped waiting: show what it has, so the same change is not made twice
        if (timedOut(e)) await Promise.all([reload?.(), refresh()]);
        return null;
      } finally {
        running.current = false;
        setBusy(null);
      }
    },
    [office, reload, refresh],
  );

  return { act, busy };
}

export type Act = ReturnType<typeof useAct>["act"];
/** What a part of a screen needs to make changes. */
export interface Changes { act: Act; busy: string | null }

/** Run something that saves a file; what went wrong is shown. */
export function useDownload() {
  const { office } = useAttendance();
  const [busy, setBusy] = useState(false);
  const download = useCallback(
    async (name: string, query: Query = {}) => {
      setBusy(true);
      try {
        await attendance.download(name, { office, ...query });
      } catch (e) {
        toast.error(textOf(e, "The file could not be made. Please try again."));
      } finally {
        setBusy(false);
      }
    },
    [office],
  );
  return { download, busy };
}
