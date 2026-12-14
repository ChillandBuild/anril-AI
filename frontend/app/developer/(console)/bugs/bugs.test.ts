import { describe, expect, it } from "vitest";
import { bugActions, bugText, type Bug } from "./bugs";

const bug = (over: Partial<Bug>): Bug => ({
  id: "1", source: "admin_report", title: "SMS says off", detail: { note: "SMS says off" }, status: "new", severity: "warning",
  pr_url: null, occurrences: 1, created_at: "", last_seen_at: "", business: null, ...over,
});

describe("bug list", () => {
  it("offers only moves that change something", () => {
    expect(bugActions("new").map((a) => a.to)).toEqual(["needs_human", "merged", "dismissed"]);
    expect(bugActions("needs_human").map((a) => a.to)).toEqual(["merged", "dismissed"]);
    expect(bugActions("merged").map((a) => a.to)).toEqual(["new"]);
    expect(bugActions("dismissed").map((a) => a.to)).toEqual(["new"]);
  });

  it("shows the full text once, not the title twice", () => {
    expect(bugText(bug({}))).toBeNull();
    expect(bugText(bug({ detail: { note: "SMS says off\nbut it is on" } }))).toBe("but it is on");
    expect(bugText(bug({ title: "Long no", detail: { note: "Long note" } }))).toBe("Long note"); // the title was cut
    expect(bugText(bug({ title: "Job failing", detail: { error: "Timed out" } }))).toBe("Timed out");
    expect(bugText(bug({ title: "Job failing", detail: {} }))).toBeNull();
  });
});
