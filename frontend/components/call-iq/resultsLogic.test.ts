import { describe, expect, it } from "vitest";
import type { ResultsPerson, ResultsRow } from "@/lib/callIqApi";
import { callbacksValue, changeLabel, connectPct, inShort } from "./resultsLogic";

const person = (name: string, calls: number, connected: number, visits = 0): ResultsPerson => ({
  caller_id: name, name, calls, connected, visits, orders: 0,
});
const totals = (extra: Partial<ResultsRow> = {}): ResultsRow => ({ calls: 40, connected: 20, orders: 3, revenue_paise: 1250000, ...extra });
const team = [person("Anitha", 20, 15, 5), person("Bala", 12, 4, 2), person("Chitra", 3, 0, 0)];

describe("changeLabel", () => {
  it("gives a percent against the period before", () => {
    expect(changeLabel(112, 100, "month")).toBe("+12% vs last month");
    expect(changeLabel(50, 100, "today")).toBe("−50% vs yesterday by this time");
    expect(changeLabel(15, 10, "7d")).toBe("+50% vs the 7 days before");
    expect(changeLabel(11, 10, "30d")).toBe("+10% vs the 30 days before");
  });
  it("shows the plain number when there was nothing before", () => {
    expect(changeLabel(7, 0, "today")).toBe("+7 vs yesterday by this time");
  });
  it("says same when nothing changed", () => {
    expect(changeLabel(4, 4, "month")).toBe("Same as last month");
    expect(changeLabel(0, 0, "today")).toBe("Same as yesterday by this time");
  });
  it("falls back to a number when the percent rounds to nothing", () => {
    expect(changeLabel(1001, 1000, "today")).toBe("+1 vs yesterday by this time");
  });
});

describe("callbacksValue", () => {
  it("shows late of total, none due, or that the lookup failed", () => {
    expect(callbacksValue({ late: 2, total: 5 })).toBe("2 of 5");
    expect(callbacksValue({ late: 0, total: 0 })).toBe("None due");
    expect(callbacksValue(null)).toBe("Couldn't load");
  });
});

describe("connectPct", () => {
  it("is a whole percent, or null with no calls", () => {
    expect(connectPct({ calls: 3, connected: 1 })).toBe(33);
    expect(connectPct({ calls: 0, connected: 0 })).toBeNull();
  });
});

describe("inShort", () => {
  it("says money, best at visits, lowest connect rate and late callbacks", () => {
    expect(inShort(totals(), team, true, { late: 3, total: 10 })).toBe(
      "₹12,500 in sales from 3 orders. Anitha booked the most visits (5). Bala has the lowest connect rate (33%). 3 scheduled calls were late.",
    );
  });
  it("leaves out money without permission", () => {
    const text = inShort(totals({ revenue_paise: undefined }), team, false) ?? "";
    expect(text).not.toContain("₹");
    expect(text).toContain("Anitha booked the most visits");
    expect(inShort(totals(), team, false)).not.toContain("₹");
  });
  it("leaves out parts with no data", () => {
    expect(inShort(totals({ revenue_paise: 0 }), [person("Anitha", 20, 15), person("Bala", 12, 4)], true, { late: 0, total: 4 }))
      .toBe("Bala has the lowest connect rate (33%).");
    expect(inShort(totals(), [person("Anitha", 20, 15, 1)], true)).toBe("₹12,500 in sales from 3 orders. Anitha booked the most visits (1).");
  });
  it("ignores people with fewer than 5 calls for the connect rate", () => {
    expect(inShort(totals({ revenue_paise: 0 }), [person("Anitha", 20, 15), person("Chitra", 4, 0)], true)).toBeNull();
  });
  it("says one late call in the singular", () => {
    expect(inShort(totals({ revenue_paise: 0 }), [], true, { late: 1, total: 2 })).toBe("1 scheduled call was late.");
  });
  it("shows nothing for an empty period", () => {
    expect(inShort(totals({ calls: 0, connected: 0, orders: 0, revenue_paise: 0 }), team, true, { late: 2, total: 2 })).toBeNull();
  });
});
