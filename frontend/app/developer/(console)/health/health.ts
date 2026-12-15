// What GET /developer/health returns (backend/app/services/backend_health.py), and the small rules the tiles use.

export type Severity = "critical" | "warning" | "info";

export interface FailedJob { job: string; steps: string[]; tests: string[] }

export interface TestRun {
  sha: string;
  title: string;
  conclusion: string | null;
  at: string | null;
  url: string | null;
  failed: FailedJob[];
}

export interface ErrorKind { id: string; title: string; count: number; first: string; last: string; severity: Severity; example: string }

export interface TimelineItem {
  kind: "deploy" | "restart";
  at: string;
  status: string;
  text: string;
  commit?: string;
  seconds?: number | null;
}

/** Each part is read on its own: `problem` set means that part could not be read (e.g. a missing key). */
export interface BackendHealth {
  checked_at: string;
  server: {
    problem: string | null;
    live?: { commit: string; message: string; since: string } | null;
    restarts?: { at: string; reason: string; back_at: string | null }[];
    timeline?: TimelineItem[];
    capped?: boolean;
  };
  tests: { problem: string | null; run?: TestRun | null };
  /** kinds is the 30 most common; total_kinds, high and lines count all of them. */
  errors: { problem: string | null; kinds?: ErrorKind[]; total_kinds?: number; high?: number; lines?: number; capped?: boolean };
}

export const SEVERITY: Record<Severity, { label: string; badge: string }> = {
  critical: { label: "High", badge: "bg-rose-50 text-rose-700" },
  warning: { label: "Normal", badge: "bg-amber-50 text-amber-700" },
  info: { label: "Low", badge: "bg-surface-mid text-ink-secondary" },
};

/** Same rule as the Schedulers page's red "down": failed in the last 24 h or on its last run, and not paused. */
export function failingJobs(jobs: { paused: boolean; last_status: string | null; errors_24h: number }[]): number {
  return jobs.filter((j) => !j.paused && (j.errors_24h > 0 || j.last_status === "error")).length;
}

export function errorsTile(kinds: { severity: Severity; count: number }[]) {
  return {
    kinds: kinds.length,
    high: kinds.filter((k) => k.severity === "critical").length,
    lines: kinds.reduce((sum, k) => sum + k.count, 0),
  };
}

export type Tone = "good" | "warn" | "bad";

export function testsTile(run: { conclusion: string | null; failed: FailedJob[] } | null | undefined): { tone: Tone; label: string } {
  if (!run) return { tone: "warn", label: "No finished run yet" };
  if (run.conclusion === "success") return { tone: "good", label: "Passing" };
  if (run.conclusion === "failure") {
    const tests = run.failed.reduce((sum, f) => sum + f.tests.length, 0);
    if (tests) return { tone: "bad", label: `${tests} ${tests === 1 ? "test" : "tests"} failing` };
    return { tone: "bad", label: run.failed.length ? `${run.failed.map((f) => f.job).join(", ")} failed` : "Failed" };
  }
  const word = run.conclusion ?? "unknown";
  return { tone: "warn", label: word.charAt(0).toUpperCase() + word.slice(1).replace(/_/g, " ") };
}

export function seconds(total: number | null | undefined): string {
  if (total == null) return "";
  const min = Math.floor(total / 60);
  return min ? `${min} min ${total % 60} s` : `${total} s`;
}
