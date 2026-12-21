import { describe, expect, it } from "vitest";
import type { AdvanceOptions } from "@/lib/myBusinessApi";
import { CANCEL_DAY_CHOICES, cancelChanged, cancelLine, optionsChanged, remindersChanged } from "./paymentsDraft";

const o = (a: boolean, b: boolean): AdvanceOptions => ({ staff_can_change: a, ai_pay_full: b });

describe("optionsChanged", () => {
  it("compares both switches", () => {
    expect(optionsChanged(o(true, false), o(true, false))).toBe(false);
    expect(optionsChanged(o(true, false), o(false, false))).toBe(true);
    expect(optionsChanged(o(true, false), o(true, true))).toBe(true);
  });
  it("ignores a missing side", () => {
    expect(optionsChanged(null, o(true, true))).toBe(false);
    expect(optionsChanged(o(true, true), null)).toBe(false);
  });
});

describe("remindersChanged", () => {
  it("is true only when both are known and differ", () => {
    expect(remindersChanged(true, false)).toBe(true);
    expect(remindersChanged(true, true)).toBe(false);
    expect(remindersChanged(null, true)).toBe(false);
  });
});

describe("cancel unpaid orders", () => {
  it("offers Off and 3 to 30 days", () => {
    expect(CANCEL_DAY_CHOICES[0]).toBe(3);
    expect(CANCEL_DAY_CHOICES[CANCEL_DAY_CHOICES.length - 1]).toBe(30);
    expect(CANCEL_DAY_CHOICES).toHaveLength(28);
  });
  it("is changed only when both are known and differ", () => {
    expect(cancelChanged(8, 10)).toBe(true);
    expect(cancelChanged(8, null)).toBe(true);
    expect(cancelChanged(null, null)).toBe(false);
    expect(cancelChanged(undefined, 8)).toBe(false);
  });
  it("says what happens, in plain words", () => {
    expect(cancelLine(null)).toMatch(/^Off/);
    expect(cancelLine(8)).toContain("day 8");
    expect(cancelLine(8)).toContain("nothing");
  });
});
