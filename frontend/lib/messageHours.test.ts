import { describe, expect, it } from "vitest";
import { DEFAULT_MESSAGE_HOURS, validateMessageHours } from "./messageHours";

const ok = { on: true, days: [0, 1, 2], start: "09:00", end: "21:00" };

describe("validateMessageHours", () => {
  it("accepts a normal window and the default", () => {
    expect(validateMessageHours(ok)).toBeNull();
    expect(validateMessageHours(DEFAULT_MESSAGE_HOURS)).toBeNull();
  });
  it("accepts an overnight window", () => {
    expect(validateMessageHours({ ...ok, start: "20:00", end: "02:00" })).toBeNull();
  });
  it("needs a day when on", () => {
    expect(validateMessageHours({ ...ok, days: [] })).toBe("Pick at least one day");
  });
  it("refuses start equal to end when on", () => {
    expect(validateMessageHours({ ...ok, end: "09:00" })).toBe("Start and end can't be the same");
  });
  it("needs both times", () => {
    expect(validateMessageHours({ ...ok, start: "" })).toBe("Pick a start and an end time");
  });
  it("is always valid when off", () => {
    expect(validateMessageHours({ on: false, days: [], start: "09:00", end: "09:00" })).toBeNull();
  });
});
