import { describe, expect, it } from "vitest";
import {
  cappedText, connectTone, connectedText, idleBannerText, moveResultText, moveTargets, notLoggedInToday, pastTimeText, providerLabel,
  talkTime, vsLabel, waitText,
} from "./liveLogic";

describe("connectTone", () => {
  it("is ok at 40% and above, amber below", () => {
    expect(connectTone(40)).toBe("ok");
    expect(connectTone(73)).toBe("ok");
    expect(connectTone(39)).toBe("amber");
    expect(connectTone(0)).toBe("amber");
  });
});

describe("vsLabel", () => {
  it("compares with yesterday by this time", () => {
    expect(vsLabel(10, 7)).toBe("+3 vs yesterday by this time");
    expect(vsLabel(4, 4)).toBe("Same as yesterday by this time");
    expect(vsLabel(3, 5)).toBe("−2 vs yesterday by this time");
  });
});

describe("talkTime", () => {
  it("reads seconds as plain time", () => {
    expect(talkTime(0)).toBe("0 min");
    expect(talkTime(45)).toBe("45 s");
    expect(talkTime(600)).toBe("10 min");
    expect(talkTime(3900)).toBe("1 h 5 min");
  });
});

describe("pastTimeText / waitText", () => {
  it("counts callbacks past their time, never calling them late", () => {
    expect(pastTimeText(0)).toBe("");
    expect(pastTimeText(1)).toBe("1 past their time");
    expect(pastTimeText(3)).toBe("3 past their time");
  });
  it("names the oldest wait, or nothing", () => {
    expect(waitText(null)).toBe("");
    expect(waitText(9)).toBe("oldest waited 9 min");
    expect(waitText(75)).toBe("oldest waited 1h 15m");
  });
});

describe("providerLabel", () => {
  it("maps the provider to Cloud / SIM", () => {
    expect(providerLabel("telecmi")).toBe("Cloud");
    expect(providerLabel("sim_basic")).toBe("SIM");
    expect(providerLabel(null)).toBeNull();
    expect(providerLabel(undefined)).toBeNull();
  });
});

describe("idleBannerText", () => {
  it("says who has not logged in and how many leads wait", () => {
    expect(idleBannerText("Priya", 14)).toBe("Priya has not logged in today. 14 leads are waiting.");
    expect(idleBannerText("Priya", 1)).toBe("Priya has not logged in today. 1 lead is waiting.");
  });
});

describe("notLoggedInToday", () => {
  // 12:30 PM IST, 22 Nov; IST midnight that day is 21 Nov 18:30 UTC.
  const now = new Date("2026-11-22T07:00:00Z");
  it("is true when the status last changed before today's IST midnight, or is unknown", () => {
    expect(notLoggedInToday("2026-11-21T18:29:00Z", now)).toBe(true);
    expect(notLoggedInToday(null, now)).toBe(true);
    expect(notLoggedInToday(undefined, now)).toBe(true);
  });
  it("is false for someone who worked today and then logged out", () => {
    expect(notLoggedInToday("2026-11-21T18:30:00Z", now)).toBe(false);
    expect(notLoggedInToday("2026-11-22T03:30:00Z", now)).toBe(false);
  });
  it("uses the IST day, not the UTC day", () => {
    // 00:30 IST on 22 Nov is still 21 Nov in UTC: a change at 23:00 IST on 21 Nov is before today.
    const earlyIst = new Date("2026-11-21T19:00:00Z");
    expect(notLoggedInToday("2026-11-21T17:30:00Z", earlyIst)).toBe(true);
    expect(notLoggedInToday("2026-11-21T18:45:00Z", earlyIst)).toBe(false);
  });
});

describe("moveTargets", () => {
  it("leaves out the person whose leads move", () => {
    const people = [{ caller_id: "a", name: "Asha" }, { caller_id: "b", name: "Bala" }];
    expect(moveTargets(people, "a")).toEqual([{ caller_id: "b", name: "Bala" }]);
  });
});

describe("moveResultText", () => {
  it("names the one person who got the leads", () => {
    expect(moveResultText({ moved: 14, to: [{ name: "Karthik", count: 14 }], no_one_free: false }, true)).toBe("Moved 14 leads to Karthik");
    expect(moveResultText({ moved: 1, to: [{ name: "Karthik", count: 1 }], no_one_free: false }, true)).toBe("Moved 1 lead to Karthik");
  });
  it("lists everyone when shared evenly", () => {
    const out = moveResultText({ moved: 5, to: [{ name: "Bala", count: 3 }, { name: "Dev", count: 2 }], no_one_free: false }, false);
    expect(out).toBe("Moved 5 leads: Bala 3, Dev 2");
  });
  it("explains when nobody can take them", () => {
    expect(moveResultText({ moved: 0, to: [], no_one_free: true }, true)).toBe("That person can't take leads right now.");
    expect(moveResultText({ moved: 0, to: [], no_one_free: true }, false)).toBe("Nobody else is free right now.");
  });
  it("says when there was nothing to move", () => {
    expect(moveResultText({ moved: 0, to: [], no_one_free: false }, false)).toBe("No open leads to move.");
    expect(moveResultText({ moved: 0, to: [], no_one_free: false, kept: 0 }, false)).toBe("No open leads to move.");
  });
  it("says everyone already has a caller when every lead stayed with its holder", () => {
    expect(moveResultText({ moved: 0, to: [], no_one_free: false, kept: 6 }, false)).toBe("Everyone on this list already has a caller.");
  });
});

describe("cappedText", () => {
  it("adds a line only when capped, worded for a list or a person", () => {
    const base = { moved: 10000, to: [], no_one_free: false };
    expect(cappedText(base, true)).toBe("");
    expect(cappedText({ ...base, capped: true }, true)).toBe(" Only the first 10,000 moved; give the list again for the rest.");
    expect(cappedText({ ...base, capped: true }, false)).toBe(" Only the first 10,000 moved; move again for the rest.");
  });
});

describe("connectedText", () => {
  it("shows the count with its share of the calls", () => {
    expect(connectedText(3, 5)).toBe("3 · 60%");
    expect(connectedText(0, 0)).toBe("0");
    expect(connectedText(undefined, 4)).toBe("0 · 0%");
  });
});
