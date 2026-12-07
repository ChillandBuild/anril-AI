import { describe, expect, it } from "vitest";
import { couldntAnswerCountText } from "./couldntAnswerText";

describe("couldntAnswerCountText", () => {
  it("returns null before the count loads or on failure", () => {
    expect(couldntAnswerCountText(null)).toBeNull();
  });
  it("returns null when nothing is waiting", () => {
    expect(couldntAnswerCountText(0)).toBeNull();
  });
  it("uses the singular for one", () => {
    expect(couldntAnswerCountText(1)).toBe("1 question in the last 30 days");
  });
  it("uses the plural for many", () => {
    expect(couldntAnswerCountText(12)).toBe("12 questions in the last 30 days");
  });
});
