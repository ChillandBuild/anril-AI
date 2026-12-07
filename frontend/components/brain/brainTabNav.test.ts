import { describe, expect, it } from "vitest";
import { nextTabIndex } from "./brainTabNav";

describe("nextTabIndex", () => {
  it("right wraps to first", () => {
    expect(nextTabIndex(4, "ArrowRight", 5)).toBe(0);
  });
  it("right moves on", () => {
    expect(nextTabIndex(1, "ArrowRight", 5)).toBe(2);
  });
  it("left wraps to last", () => {
    expect(nextTabIndex(0, "ArrowLeft", 5)).toBe(4);
  });
  it("home and end", () => {
    expect(nextTabIndex(2, "Home", 5)).toBe(0);
    expect(nextTabIndex(2, "End", 5)).toBe(4);
  });
  it("an empty list stays at zero", () => {
    expect(nextTabIndex(0, "ArrowRight", 0)).toBe(0);
  });
});
