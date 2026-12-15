import { describe, expect, it } from "vitest";
import { errorsTile, failingJobs, seconds, testsTile } from "./health";

describe("backend health tiles", () => {
  it("counts a job as failing the way the Schedulers page does, paused ones left out", () => {
    expect(failingJobs([
      { paused: false, last_status: "error", errors_24h: 0 },
      { paused: false, last_status: "success", errors_24h: 2 },
      { paused: true, last_status: "error", errors_24h: 5 },
      { paused: false, last_status: "missed", errors_24h: 0 },
    ])).toBe(2);
  });

  it("sums error kinds and how many are High", () => {
    expect(errorsTile([
      { severity: "critical", count: 25 }, { severity: "warning", count: 3 }, { severity: "info", count: 9 },
    ])).toEqual({ kinds: 3, high: 1, lines: 37 });
    expect(errorsTile([])).toEqual({ kinds: 0, high: 0, lines: 0 });
  });

  it("says what the latest test run means", () => {
    expect(testsTile({ conclusion: "success", failed: [] })).toEqual({ tone: "good", label: "Passing" });
    expect(testsTile({ conclusion: "failure", failed: [{ job: "Backend Tests", steps: [], tests: ["a", "b"] }] }))
      .toEqual({ tone: "bad", label: "2 tests failing" });
    expect(testsTile({ conclusion: "failure", failed: [{ job: "Frontend Lint & Typecheck", steps: ["Lint"], tests: [] }] }))
      .toEqual({ tone: "bad", label: "Frontend Lint & Typecheck failed" });
    expect(testsTile({ conclusion: "cancelled", failed: [] })).toEqual({ tone: "warn", label: "Cancelled" });
    expect(testsTile(null)).toEqual({ tone: "warn", label: "No finished run yet" });
  });

  it("writes a build time short", () => {
    expect(seconds(90)).toBe("1 min 30 s");
    expect(seconds(45)).toBe("45 s");
    expect(seconds(null)).toBe("");
  });
});
