import { describe, expect, it } from "vitest";
import { addDays, datePresets, monthDays, rangeLabel, rangeOf, shiftMonth } from "./dateRanges";

const at = (iso: string) => new Date(`${iso}T10:00:00`);
const preset = (now: string, label: string, firstDay = "") =>
  datePresets(at(now), firstDay).find((item) => item.label === label);

describe("datePresets", () => {
  it("counts today as one of the days", () => {
    expect(preset("2026-12-13", "Last 7 days")).toMatchObject({ from: "2026-12-07", to: "2026-12-13" });
    expect(preset("2026-12-13", "Last 30 days")).toMatchObject({ from: "2026-11-14", to: "2026-12-13" });
  });

  it("ends This month today and Last month on its real last day", () => {
    expect(preset("2026-12-13", "This month")).toMatchObject({ from: "2026-12-01", to: "2026-12-13" });
    expect(preset("2028-03-05", "Last month")).toMatchObject({ from: "2028-02-01", to: "2028-02-29" });
  });

  it("goes back a year for Last month in January", () => {
    expect(preset("2027-01-10", "Last month")).toMatchObject({ from: "2026-12-01", to: "2026-12-31" });
  });

  it("offers Everything only when the first day of data is known", () => {
    expect(preset("2026-12-13", "Everything")).toBeUndefined();
    expect(preset("2026-12-13", "Everything", "2026-10-06")).toMatchObject({ from: "2026-10-06", to: "2026-12-13" });
  });
});

describe("monthDays", () => {
  it("puts the 1st under its weekday, with Sunday first", () => {
    const december = monthDays("2026-12");
    expect(december.lead).toBe(2); // 1 Dec 2026 is a Tuesday
    expect(december.days).toHaveLength(31);
    expect(december.days[0]).toBe("2026-12-01");
    expect(december.days[30]).toBe("2026-12-31");
  });

  it("knows leap years", () => {
    expect(monthDays("2028-02").days).toHaveLength(29);
    expect(monthDays("2026-02").days).toHaveLength(28);
  });
});

describe("shiftMonth and addDays", () => {
  it("cross the year end", () => {
    expect(shiftMonth("2026-12", 1)).toBe("2027-01");
    expect(shiftMonth("2027-01", -1)).toBe("2026-12");
    expect(addDays("2026-12-31", 1)).toBe("2027-01-01");
    expect(addDays("2026-03-01", -1)).toBe("2026-02-28");
  });
});

describe("rangeOf", () => {
  it("puts the earlier day first whichever was tapped first", () => {
    expect(rangeOf("2026-12-10", "2026-12-02")).toEqual({ from: "2026-12-02", to: "2026-12-10" });
    expect(rangeOf("2026-12-02", "2026-12-10")).toEqual({ from: "2026-12-02", to: "2026-12-10" });
  });

  it("allows a single day", () => {
    expect(rangeOf("2026-12-02", "2026-12-02")).toEqual({ from: "2026-12-02", to: "2026-12-02" });
  });
});

describe("rangeLabel", () => {
  it("shows one date for a single day", () => {
    expect(rangeLabel("2026-12-12", "2026-12-12")).toBe("12 Dec 2026");
  });

  it("asks for dates when one is missing", () => {
    expect(rangeLabel("", "2026-12-12")).toBe("Pick dates");
  });

  it("shows both years when the range crosses one", () => {
    expect(rangeLabel("2025-12-20", "2026-01-05")).toBe("20 Dec 2025 – 5 Jan 2026");
  });
});
