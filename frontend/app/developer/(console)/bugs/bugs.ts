export type BugView = "open" | "fixed" | "dismissed";
export type BugStatus = "new" | "diagnosing" | "pr_open" | "needs_human" | "merged" | "dismissed";

export interface Bug {
  id: string;
  source: "admin_report" | "wrong_ai_reply" | "health_check" | "ci_failure" | "render_log";
  title: string;
  detail: {
    note?: string; error?: string; section?: string; reported_by?: string; lead_id?: string; message_id?: string;
    /** Failed tests (services/bug_scan.py). */
    commit?: string; run_url?: string | null; passed_again?: { commit: string; at: string };
  };
  status: BugStatus;
  severity: "critical" | "warning" | "info";
  pr_url: string | null;
  occurrences: number;
  created_at: string;
  last_seen_at: string;
  business: string | null;
}

export interface BugList {
  items: Bug[];
  counts: Record<BugView, number>;
}

export const SOURCES: Record<Bug["source"], string> = {
  admin_report: "Admin report",
  wrong_ai_reply: "Wrong AI reply",
  health_check: "Background job",
  ci_failure: "Failed tests",
  render_log: "Server error",
};

export const STATUSES: Record<BugStatus, { label: string; badge: string }> = {
  new: { label: "New", badge: "bg-primary-light text-primary" },
  diagnosing: { label: "Being looked at", badge: "bg-amber-50 text-amber-700" },
  pr_open: { label: "Fix waiting for review", badge: "bg-amber-50 text-amber-700" },
  needs_human: { label: "Needs a person", badge: "bg-rose-50 text-rose-700" },
  merged: { label: "Fixed", badge: "bg-emerald-50 text-emerald-700" },
  dismissed: { label: "Dismissed", badge: "bg-surface-mid text-ink-secondary" },
};

const MOVES: { to: BugStatus; label: string }[] = [
  { to: "needs_human", label: "Needs a person" },
  { to: "merged", label: "Mark fixed" },
  { to: "dismissed", label: "Dismiss" },
];

export function bugActions(status: BugStatus): { to: BugStatus; label: string }[] {
  if (status === "merged" || status === "dismissed") return [{ to: "new", label: "Reopen" }];
  return MOVES.filter((m) => m.to !== status);
}

const PLATFORM: Bug["source"][] = ["health_check", "ci_failure", "render_log"];

/** The small grey line under a bug: where it came from and what it is about. */
export function bugFacts(bug: Bug): string[] {
  const { section, reported_by, message_id, commit, passed_again } = bug.detail;
  return [
    SOURCES[bug.source],
    bug.business ?? (PLATFORM.includes(bug.source) ? "All clients" : "No client"),
    section && `${section} page`,
    reported_by && `from ${reported_by}`,
    message_id && `message ${message_id}`,
    commit && `commit ${commit}`,
    passed_again && `passed again at ${passed_again.commit}`,
    bug.severity !== "warning" && (bug.severity === "info" ? "low priority" : "critical"),
  ].filter((f): f is string => Boolean(f));
}

/** The reporter's words or the error, without the first line when the title already shows it. */
export function bugText(bug: Bug): string | null {
  const text = bug.detail.note ?? bug.detail.error ?? null;
  if (text === bug.title) return null;
  return text?.startsWith(`${bug.title}\n`) ? text.slice(bug.title.length + 1) : text;
}
