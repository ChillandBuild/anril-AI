import { describe, expect, it } from "vitest";
import { freeUp, nextLevel } from "./LimitPanel";

const slots = (filled: Record<number, number>) => Array.from({ length: 24 }, (_, i) => filled[i] ?? 0);

describe("freeUp", () => {
  it("points at the oldest hour that still has people", () => {
    expect(freeUp(slots({ 6: 2, 10: 18, 23: 1 }))).toBe("2 people within 7 h");
  });
  it("says within the hour for the oldest slot", () => {
    expect(freeUp(slots({ 0: 1 }))).toBe("1 person within the hour");
  });
  it("is null when nobody is counted", () => {
    expect(freeUp(slots({}))).toBeNull();
  });
});

describe("nextLevel", () => {
  it("asks a starter business to verify, not to use half its limit", () => {
    expect(nextLevel(250)).toEqual({ name: "2,000 a day", how: "verify your business" });
  });
  it("uses the half-limit rule from 2,000 up", () => {
    expect(nextLevel(2000)).toEqual({ name: "10,000 a day", how: "use half your limit (1,000) in 7 days" });
  });
  it("names the unlimited level, and has none above it", () => {
    expect(nextLevel(100000)).toEqual({ name: "no daily limit", how: "use half your limit (50,000) in 7 days" });
    expect(nextLevel(1_000_000)).toBeNull();
  });
});
