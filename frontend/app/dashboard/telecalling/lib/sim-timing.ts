/** How long a SIM call lasted, kept pure so it is unit-tested. Inputs hold IST "YYYY-MM-DDTHH:MM" text. */
import type { CallLog } from "@/lib/api";
import { fromIstInputs, toIstInputs } from "@/lib/call-wrapup";

export interface SimTimes {
  startedAt: string;
  endedAt: string;
  /** The length the phone app read from the phone's own call log. It is the truth: never edited, never re-sent. */
  measuredSeconds: number | null;
}

/** Mirrors MAX_CALL_SECONDS in the server's calls.py. */
const MAX_CALL_SECONDS = 24 * 60 * 60;

export function toDateTimeInput(date: Date): string {
  const { date: d, time: t } = toIstInputs(date);
  return `${d}T${t}`;
}

function inputToIso(value: string): string | undefined {
  const [d, t] = value.split("T");
  return d && t ? fromIstInputs(d, t)?.toISOString() : undefined;
}

export function typedSeconds(startedAt: string, endedAt: string): number | null {
  const start = inputToIso(startedAt);
  const end = inputToIso(endedAt);
  if (!start || !end) return null;
  return Math.max(0, Math.round((new Date(end).getTime() - new Date(start).getTime()) / 1000));
}

/**
 * Timing for a wrap-up opened later, from the pending list. The end is never guessed as "now": days
 * later that turned a 55-second call into a 6-day one, which the server refused to save.
 */
export function simTimingFromLog(
  log: Pick<CallLog, "call_sid" | "duration_seconds" | "created_at" | "manual_started_at" | "manual_ended_at">,
): SimTimes {
  return {
    startedAt: toDateTimeInput(new Date(log.manual_started_at ?? log.created_at)),
    endedAt: log.manual_ended_at ? toDateTimeInput(new Date(log.manual_ended_at)) : "",
    measuredSeconds: log.call_sid ? log.duration_seconds ?? null : null,
  };
}

export function simTimingProblem(t: SimTimes): string | null {
  if (t.measuredSeconds !== null) return null;
  return (typedSeconds(t.startedAt, t.endedAt) ?? 0) > MAX_CALL_SECONDS
    ? "A call can't last more than 24 hours. Tap Edit and check when it started and ended."
    : null;
}

export function simTimingPayload(t: SimTimes): { duration_seconds?: number; manual_started_at?: string; manual_ended_at?: string } {
  if (t.measuredSeconds !== null) return {};
  return {
    duration_seconds: typedSeconds(t.startedAt, t.endedAt) ?? undefined,
    manual_started_at: inputToIso(t.startedAt),
    manual_ended_at: inputToIso(t.endedAt),
  };
}

/** A 422 can mean an old page after an update or a value the server refuses, so always show its reason. */
export function wrapupSaveError(err: unknown): string {
  if (!(err instanceof Error)) return "Failed to submit wrap-up";
  return (err as Error & { status?: number }).status === 422
    ? `Couldn't save the wrap-up: ${err.message}. Refresh the page and try once more.`
    : err.message;
}
