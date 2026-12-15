import { describe, expect, it } from "vitest";
import { bugActions, bugFacts, bugText, type Bug } from "./bugs";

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

describe("bug facts", () => {
  it("says a platform error is about all clients, and gives a test bug's commits", () => {
    expect(bugFacts(bug({ source: "render_log", severity: "critical", detail: {} })))
      .toEqual(["Server error", "All clients", "critical"]);
    expect(bugFacts(bug({ source: "ci_failure", status: "merged", detail: { commit: "38576376", passed_again: { commit: "0e6f7bfd", at: "" } } })))
      .toEqual(["Failed tests", "All clients", "commit 38576376", "passed again at 0e6f7bfd"]);
    expect(bugFacts(bug({ business: "Demo Shop", detail: { section: "modules", reported_by: "a@x.test" } })))
      .toEqual(["Admin report", "Demo Shop", "modules page", "from a@x.test"]);
  });
});
