import { describe, expect, it } from "vitest";
import { keepKnown, matchPeople, reasonChips, tabsFor, toggleAll, weekRangeLabel, type LeftOutPerson } from "./leftOut";

const person = (phone: string, name: string | null = null, reasons: LeftOutPerson["reasons"] = { weekly_limit: 2 }): LeftOutPerson =>
  ({ phone, name, reasons });

describe("weekRangeLabel", () => {
  it("writes Sunday to Saturday", () => {
    expect(weekRangeLabel("2026-11-15", "2026-11-21")).toBe("Sun 15 Nov – Sat 21 Nov");
  });
});

describe("matchPeople", () => {
  const people = [person("919876543210", "Ravi Kumar"), person("919811122233", "Priya"), person("918000000001", null)];

  it("returns everyone for an empty query", () => {
    expect(matchPeople(people, "  ")).toHaveLength(3);
  });
  it("matches names case-insensitively", () => {
    expect(matchPeople(people, "ravi").map((p) => p.phone)).toEqual(["919876543210"]);
  });
  it("matches digits inside the phone", () => {
    expect(matchPeople(people, "98765").map((p) => p.phone)).toEqual(["919876543210"]);
  });
  it("ignores spaces and plus in a phone query", () => {
    expect(matchPeople(people, "+91 98765 43210").map((p) => p.phone)).toEqual(["919876543210"]);
  });
  it("does not match a name query against phones of people without a name", () => {
    expect(matchPeople(people, "zzz")).toEqual([]);
  });
});

describe("toggleAll", () => {
  const shown = Array.from({ length: 300 }, (_, i) => person(`9190000${String(i).padStart(5, "0")}`));

  it("picks every person in the search result", () => {
    expect(toggleAll(new Set(), shown, true).size).toBe(300);
  });
  it("removes only those in the search result", () => {
    const picked = new Set(["outside", ...shown.map((p) => p.phone)]);
    const next = toggleAll(picked, shown, false);
    expect(Array.from(next)).toEqual(["outside"]);
  });
  it("does not change the set it was given", () => {
    const picked = new Set<string>();
    toggleAll(picked, shown, true);
    expect(picked.size).toBe(0);
  });
});

describe("keepKnown", () => {
  it("drops phones no longer listed", () => {
    const next = keepKnown(new Set(["a", "b"]), [person("a")]);
    expect(Array.from(next)).toEqual(["a"]);
  });
});

describe("tabsFor", () => {
  it("counts everyone who has each reason, so one person can be under two tabs", () => {
    const people = [
      person("1", "A", { said_no: "2026-12-02T09:00:00+05:30", no_reply: 3 }),
      person("2", "B", { said_stop: "all" }),
      person("3", "C", { weekly_limit: 2 }),
    ];
    expect(tabsFor(people)).toEqual([
      { key: "all", label: "All", count: 3 },
      { key: "said_stop", label: "Opted out", count: 1 },
      { key: "said_no", label: "Said no", count: 1 },
      { key: "no_reply", label: "Not replying", count: 1 },
      { key: "weekly_limit", label: "Weekly limit", count: 1 },
    ]);
  });
  it("leaves out tabs nobody is under", () => {
    expect(tabsFor([person("1")]).map((t) => t.key)).toEqual(["all", "weekly_limit"]);
  });
});

describe("reasonChips", () => {
  it("says what each reason means for the person, in the skip order", () => {
    const chips = reasonChips({ weekly_limit: 3, no_reply: 4, said_no: "2026-12-02T09:00:00+05:30", said_stop: "tag" });
    expect(chips.map((c) => c.text)).toEqual(["Opted out · This tag", "Said no · 2 Dec", "Not replying · 4 unanswered", "Weekly limit · 3 this week"]);
  });
  it("names opting out of everything", () => {
    expect(reasonChips({ said_stop: "all" })[0].text).toBe("Opted out · All messages");
  });
});
