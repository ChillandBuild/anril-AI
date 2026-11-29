import { describe, expect, it } from "vitest";
import { stepRateText, stepRates } from "./customersPresentation";

describe("stepRates", () => {
  it("gives each step as a whole-percent share of the first step", () => {
    expect(stepRates([{ label: "First chat", count: 100 }, { label: "Turned hot", count: 40 }, { label: "Paid", count: 8 }])).toEqual([
      { label: "Turned hot", pct: 40 },
      { label: "Paid", pct: 8 },
    ]);
  });
  it("can exceed a step-to-step rate without passing 100% of first chats", () => {
    const r = stepRates([{ label: "First chat", count: 100 }, { label: "Turned hot", count: 10 }, { label: "Paid", count: 20 }]);
    expect(r[1].pct).toBe(20);
  });
  it("is null when the first step is 0", () => {
    expect(stepRates([{ label: "A", count: 0 }, { label: "B", count: 3 }])[0].pct).toBeNull();
  });
  it("rounds and handles one step", () => {
    expect(stepRates([{ label: "A", count: 3 }, { label: "B", count: 1 }])[0].pct).toBe(33);
    expect(stepRates([{ label: "A", count: 3 }])).toEqual([]);
  });
});

describe("stepRateText", () => {
  it("reads as a share of first chats", () => {
    expect(stepRateText({ label: "Paid", pct: 8 }, "First chat")).toBe("Paid: 8% of first chats");
    expect(stepRateText({ label: "Paid", pct: null }, "First chat")).toBe("Paid: — of first chats");
  });
});
