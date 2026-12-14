"use client";
import { AlertTriangle, CheckCircle2, Circle, MinusCircle } from "lucide-react";
import type { ChecklistRow, ChecklistState } from "./setup";

const STATE: Record<ChecklistState, { icon: typeof Circle; cls: string; text: string }> = {
  done: { icon: CheckCircle2, cls: "text-success", text: "Done" },
  todo: { icon: Circle, cls: "text-warning", text: "To do" },
  skip: { icon: MinusCircle, cls: "text-ink-muted", text: "Not needed" },
  unknown: { icon: AlertTriangle, cls: "text-ink-muted", text: "Unknown" },
};

/** Read-only summary of what this client still needs. Each row opens the place that sets it. */
export function SetupChecklist({ rows, onOpen }: { rows: ChecklistRow[]; onOpen: (target: ChecklistRow["target"]) => void }) {
  const needed = rows.filter((r) => r.state !== "skip");
  const done = needed.filter((r) => r.state === "done").length;
  return (
    <section aria-label="Setup checklist" className="rounded-card border border-border bg-white p-4 shadow-sm">
      <div className="mb-3 flex items-center justify-between gap-3">
        <h3 className="text-sm font-semibold text-ink">Setup checklist</h3>
        <span className="text-xs font-medium text-ink-muted">{done} of {needed.length} done</span>
      </div>
      <ul className="grid gap-2 sm:grid-cols-2 xl:grid-cols-5">
        {rows.map((row) => {
          const s = STATE[row.state];
          return (
            <li key={row.id}>
              <button
                type="button"
                onClick={() => onOpen(row.target)}
                className="flex h-full w-full items-start gap-2 rounded-xl border border-border-subtle bg-surface-low px-3 py-2.5 text-left transition-colors hover:border-primary-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
              >
                <s.icon size={16} aria-hidden className={`mt-0.5 shrink-0 ${s.cls}`} />
                <span className="min-w-0">
                  <span className="block text-sm font-semibold text-ink">{row.label}</span>
                  <span className="sr-only">{s.text}. </span>
                  <span className="block text-xs leading-relaxed text-ink-muted">{row.detail}</span>
                </span>
              </button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
