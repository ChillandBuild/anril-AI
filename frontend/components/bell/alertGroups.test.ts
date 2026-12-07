import { describe, expect, it } from "vitest";
import { groupByDay, severityFor } from "./alertGroups";
import type { BellAlert } from "./alertKinds";

const mk = (type: string, created_at: string, id = created_at): BellAlert => ({
  id,
  type,
  title: "t",
  message: "m",
  is_read: false,
  created_at,
});

// 9am on 7 Dec 2026, India time.
const NOW = new Date("2026-12-07T09:00:00+05:30");

describe("severityFor", () => {
  it("needs_you is urgent for the urgent chat types", () => {
    expect(severityFor(mk("handover_new", "2026-12-07T08:00:00+05:30"))).toBe("urgent");
    expect(severityFor(mk("lead_hot", "2026-12-07T08:00:00+05:30"))).toBe("urgent");
  });
  it("system_error is urgent", () => {
    expect(severityFor(mk("system_error", "2026-12-07T08:00:00+05:30"))).toBe("urgent");
  });
  it("lead_replied is normal", () => {
    expect(severityFor(mk("lead_replied", "2026-12-07T08:00:00+05:30"))).toBe("normal");
  });
  it("an alert with no button or an info icon is info", () => {
    expect(severityFor(mk("milestone_achieved", "2026-12-07T08:00:00+05:30"))).toBe("info");
    expect(severityFor(mk("booking_new", "2026-12-07T08:00:00+05:30"))).toBe("info");
  });
  it("unknown type is info", () => {
    expect(severityFor(mk("zzz", "2026-12-07T08:00:00+05:30"))).toBe("info");
  });
});

describe("groupByDay", () => {
  it("groups today yesterday earlier", () => {
    const groups = groupByDay(
      [
        mk("lead_replied", "2026-12-07T00:30:00+05:30", "a"),
        mk("lead_replied", "2026-12-06T23:30:00+05:30", "b"),
        mk("lead_replied", "2026-12-03T10:00:00+05:30", "c"),
      ],
      NOW,
    );
    expect(groups.map((g) => [g.label, g.items.map((i) => i.id)])).toEqual([
      ["Today", ["a"]],
      ["Yesterday", ["b"]],
      ["Earlier this week", ["c"]],
    ]);
  });

  it("omits empty groups", () => {
    const groups = groupByDay([mk("lead_replied", "2026-12-03T10:00:00+05:30", "c")], NOW);
    expect(groups.map((g) => g.label)).toEqual(["Earlier this week"]);
    expect(groupByDay([], NOW)).toEqual([]);
  });

  it("IST midnight boundary: 23:30 IST and 00:30 IST land in different groups", () => {
    const groups = groupByDay(
      [mk("lead_replied", "2026-12-06T23:30:00+05:30", "late"), mk("lead_replied", "2026-12-07T00:30:00+05:30", "early")],
      NOW,
    );
    expect(groups.map((g) => g.label)).toEqual(["Today", "Yesterday"]);
    expect(groups[0].items[0].id).toBe("early");
    expect(groups[1].items[0].id).toBe("late");
  });

  it("newest first inside a group", () => {
    const groups = groupByDay(
      [
        mk("lead_replied", "2026-12-07T01:00:00+05:30", "old"),
        mk("lead_replied", "2026-12-07T08:00:00+05:30", "new"),
        mk("lead_replied", "2026-12-07T05:00:00+05:30", "mid"),
      ],
      NOW,
    );
    expect(groups[0].items.map((i) => i.id)).toEqual(["new", "mid", "old"]);
  });
});
