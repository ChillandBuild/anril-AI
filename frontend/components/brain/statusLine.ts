import type { BrainNextStep } from "./nextStep";
import type { BrainWaiting } from "./types";

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/**
 * The one line under the page header. The "items waiting on you" step (section "approvals") says how
 * many things need you and what they are; every other step uses its own title.
 */
export function statusLineText(step: BrainNextStep, waiting: BrainWaiting): string {
  if (step.section !== "approvals" || waiting.count <= 0) return step.title;
  const head = `${waiting.count} ${waiting.count === 1 ? "thing needs" : "things need"} you`;
  const parts = [
    waiting.consistency_count > 0 ? plural(waiting.consistency_count, "conflict", "conflicts") : "",
    waiting.failed_files.length > 0 ? plural(waiting.failed_files.length, "unreadable file", "unreadable files") : "",
    waiting.rejected_templates.length > 0 ? plural(waiting.rejected_templates.length, "rejected template", "rejected templates") : "",
  ].filter(Boolean);
  return parts.length ? `${head} · ${parts.join(", ")}` : head;
}

/**
 * The "things need you" step repeats what the Needs you tab badge already says, so the row is left out
 * then and the page opens straight on its content. Every other step still gets its row.
 */
export function showStatusLine(step: BrainNextStep, waiting: BrainWaiting): boolean {
  return !(step.section === "approvals" && waiting.count > 0);
}
