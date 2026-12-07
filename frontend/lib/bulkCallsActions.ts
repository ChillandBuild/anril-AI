/** Words and paging for the Bulk Calls buttons. Pure, so it is tested without rendering. */

export type CampaignAction = "stop" | "cancel" | "start" | "discard";

export type ActionQuestion = { title: string; description: string; confirmLabel: string; tone: "danger" | "primary" };

type AskedAbout = { name: string; total_count: number; counts: { queued: number } };

/** "1 person", "1,200 people". */
export const people = (n: number) => `${n.toLocaleString("en-IN")} ${n === 1 ? "person" : "people"}`;

/** What the "are you sure?" box says. Example: stop "New year" with 15 waiting ->
 * "Stop calling New year?" + "15 people still waiting will not be called." */
export function actionQuestion(action: CampaignAction, c: AskedAbout): ActionQuestion {
  const waiting = `${people(c.counts.queued)} still waiting will not be called.`;
  switch (action) {
    case "stop":
      return { title: `Stop calling ${c.name}?`, description: `${waiting} Calls already ringing will finish.`, confirmLabel: "Stop calling", tone: "danger" };
    case "cancel":
      return { title: `Cancel ${c.name}?`, description: waiting, confirmLabel: "Cancel campaign", tone: "danger" };
    case "start":
      return { title: `Start calling ${people(c.total_count)} now?`, description: `${c.name} starts ringing straight away. Answered calls are charged.`, confirmLabel: "Start calling", tone: "primary" };
    case "discard":
      return { title: `Discard ${c.name}?`, description: "Nobody is called, and this draft leaves your list.", confirmLabel: "Discard", tone: "danger" };
  }
}

/** The line under a long results list. Example: offset 250, 50 shown, 500 in all -> "251–300 of 500". */
export function pageInfo(offset: number, shown: number, total: number): { text: string; hasPrev: boolean; hasNext: boolean } {
  const n = (v: number) => v.toLocaleString("en-IN");
  return { text: `${n(offset + 1)}–${n(offset + shown)} of ${n(total)}`, hasPrev: offset > 0, hasNext: offset + shown < total };
}

export type CallAgainGroup = "no_answer" | "never_called" | "not_interested" | "interested";

/** The tick boxes, in order. The people not reached start ticked: ringing someone who already answered is a choice. */
export const CALL_AGAIN_GROUPS: { id: CallAgainGroup; label: string; ticked: boolean }[] = [
  { id: "no_answer", label: "No answer", ticked: true },
  { id: "never_called", label: "Never called", ticked: true },
  { id: "not_interested", label: "Not interested", ticked: false },
  { id: "interested", label: "Interested", ticked: false },
];

export function pickedTotal(counts: Record<CallAgainGroup, number>, picked: CallAgainGroup[]): number {
  return picked.reduce((sum, id) => sum + counts[id], 0);
}
