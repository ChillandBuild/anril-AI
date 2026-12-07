import { describe, expect, it } from "vitest";
import { statusLineText } from "./statusLine";
import type { BrainNextStep } from "./nextStep";
import type { BrainWaiting } from "./types";

const waitingStep: BrainNextStep = {
  title: "Finish the items waiting on you",
  detail: "x",
  label: "Review pending items",
  section: "approvals",
  needsAttention: true,
};
const file = (n: number) => Array.from({ length: n }, (_, i) => ({ id: `f${i}`, name: `f${i}.pdf` }));
const tpl = (n: number) => Array.from({ length: n }, (_, i) => ({ id: `t${i}`, name: `t${i}` }));
const waiting = (over: Partial<BrainWaiting>): BrainWaiting => ({
  count: 0,
  consistency_count: 0,
  failed_files: [],
  rejected_templates: [],
  ...over,
});

describe("statusLineText", () => {
  it("waiting step shows count and breakdown", () => {
    const w = waiting({ count: 6, consistency_count: 2, failed_files: file(3), rejected_templates: tpl(1) });
    expect(statusLineText(waitingStep, w)).toBe("6 things need you · 2 conflicts, 3 unreadable files, 1 rejected template");
  });

  it("singular for one item", () => {
    const w = waiting({ count: 1, consistency_count: 1 });
    expect(statusLineText(waitingStep, w)).toBe("1 thing needs you · 1 conflict");
  });

  it("zero groups are left out of the breakdown", () => {
    const w = waiting({ count: 3, failed_files: file(3) });
    expect(statusLineText(waitingStep, w)).toBe("3 things need you · 3 unreadable files");
  });

  it("waiting step with no groups shows the count alone", () => {
    expect(statusLineText(waitingStep, waiting({ count: 2 }))).toBe("2 things need you");
  });

  it("non-waiting step uses its own title", () => {
    const step: BrainNextStep = { title: "Automatic replies are off", detail: "d", label: "Turn on auto-reply", section: "overview", needsAttention: true };
    expect(statusLineText(step, waiting({ count: 6 }))).toBe("Automatic replies are off");
  });

  it("no attention gives the step's own title", () => {
    const step: BrainNextStep = { title: "Check an answer before customers do", detail: "d", label: "Test a customer question", section: "test", needsAttention: false };
    expect(statusLineText(step, waiting({}))).toBe("Check an answer before customers do");
  });
});
