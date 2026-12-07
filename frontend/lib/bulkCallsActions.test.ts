import { describe, expect, it } from "vitest";
import { actionQuestion, canDelete, deleteQuestion, deleteSkippedText, stillTicked, pageInfo, pickedTotal, allPages, testCampaignName, testPhoneProblem } from "./bulkCallsActions";

describe("pageInfo", () => {
  it("describes the first page of a long list", () => {
    expect(pageInfo(0, 50, 500)).toEqual({ text: "1–50 of 500", hasPrev: false, hasNext: true });
  });

  it("reaches past 200 people", () => {
    expect(pageInfo(250, 50, 500)).toEqual({ text: "251–300 of 500", hasPrev: true, hasNext: true });
  });

  it("has no next on the last, short page", () => {
    expect(pageInfo(1200, 34, 1234)).toEqual({ text: "1,201–1,234 of 1,234", hasPrev: true, hasNext: false });
  });
});

describe("actionQuestion", () => {
  const c = { name: "New year", total_count: 120, counts: { queued: 15 } };

  it("says how many people Stop will skip", () => {
    const q = actionQuestion("stop", c);
    expect(q.title).toBe("Stop calling New year?");
    expect(q.description).toContain("15 people still waiting will not be called");
    expect(q.confirmLabel).toBe("Stop calling");
  });

  it("uses the singular for one person", () => {
    expect(actionQuestion("stop", { ...c, counts: { queued: 1 } }).description).toContain("1 person still waiting");
  });

  it("asks about cancelling a scheduled campaign", () => {
    expect(actionQuestion("cancel", c).title).toBe("Cancel New year?");
  });

  it("says how many people Start will ring", () => {
    const q = actionQuestion("start", c);
    expect(q.title).toBe("Start calling 120 people now?");
    expect(q.tone).toBe("primary");
  });

  it("warns that discarding a draft calls nobody", () => {
    expect(actionQuestion("discard", c).description).toContain("Nobody is called");
  });
});

describe("pickedTotal", () => {
  const counts = { no_answer: 40, never_called: 15, not_interested: 50, interested: 15 };

  it("adds up only the ticked groups", () => {
    expect(pickedTotal(counts, ["no_answer", "never_called"])).toBe(55);
  });

  it("is zero with nothing ticked", () => {
    expect(pickedTotal(counts, [])).toBe(0);
  });
});

describe("allPages", () => {
  it("reads page after page until every row is in", async () => {
    const asked: number[] = [];
    const rows = Array.from({ length: 450 }, (_, i) => i);
    const got = await allPages(async (offset) => {
      asked.push(offset);
      return { calls: rows.slice(offset, offset + 200), total_calls: rows.length };
    });
    expect(got).toEqual(rows);
    expect(asked).toEqual([0, 200, 400]);
  });

  it("stops when a page comes back empty, even if the total says more", async () => {
    const got = await allPages(async (offset) => ({ calls: offset === 0 ? [1] : [], total_calls: 9 }));
    expect(got).toEqual([1]);
  });
});

describe("test call", () => {
  it("accepts a mobile number however it is typed", () => {
    for (const ok of ["9965560256", "+91 99655 60256", "91-9965560256"]) expect(testPhoneProblem(ok)).toBeNull();
  });

  it("says what is wrong with a number that cannot be rung", () => {
    for (const bad of ["", "12345", "abcdefghij", "9965560256, 8807233844"]) expect(testPhoneProblem(bad)).toBeTruthy();
  });

  it("names the test campaign after the real one, within the 120 letter limit", () => {
    expect(testCampaignName("  New year ")).toBe("Test: New year");
    expect(testCampaignName("x".repeat(130))).toHaveLength(120);
  });
});

describe("deleting campaigns", () => {
  const quiet = { cost_inr: 0, counts: { interested: 0, not_interested: 0, no_answer: 0 } };
  const dialled = { cost_inr: 0, counts: { interested: 0, not_interested: 0, no_answer: 4 } };

  it("only lets finished, stopped and draft ones be ticked", () => {
    expect((["done", "stopped", "draft", "running", "scheduled"] as const).map((status) => canDelete({ status })))
      .toEqual([true, true, true, false, false]);
  });

  it("asks about one campaign that never rang anyone, with no word about charges", () => {
    expect(deleteQuestion([quiet])).toEqual({
      title: "Delete 1 campaign?", description: "It leaves your list for good.", confirmLabel: "Delete", tone: "danger",
    });
  });

  it("says charges stay when any ticked one has rung people", () => {
    const q = deleteQuestion([quiet, dialled]);
    expect(q.title).toBe("Delete 2 campaigns?");
    expect(q.description).toBe("They leave your list for good. Charges for calls already made stay in your monthly total.");
  });

  it("says how many were left alone", () => {
    expect(deleteSkippedText(0)).toBeNull();
    expect(deleteSkippedText(1)).toBe("1 campaign was not deleted. If it is calling or scheduled, stop it first.");
    expect(deleteSkippedText(3)).toBe("3 campaigns were not deleted. If they are calling or scheduled, stop them first.");
  });
});

describe("stillTicked", () => {
  const picked = new Set(["pongal", "diwali"]);

  it("forgets a tick once that campaign is calling again, so it does not come back ticked later", () => {
    const rows = [{ id: "pongal", status: "running" as const }, { id: "diwali", status: "done" as const }];
    expect(Array.from(stillTicked(picked, rows))).toEqual(["diwali"]);
  });

  it("forgets a tick for a campaign that is no longer on screen", () => {
    expect(Array.from(stillTicked(picked, [{ id: "diwali", status: "done" as const }]))).toEqual(["diwali"]);
  });

  it("hands back the same set when nothing changed", () => {
    const rows = [{ id: "pongal", status: "done" as const }, { id: "diwali", status: "draft" as const }];
    expect(stillTicked(picked, rows)).toBe(picked);
  });
});
