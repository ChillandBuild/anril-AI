import { describe, expect, it } from "vitest";
import { countLabel, filterByLanguage, givenToLine, kindLabel, languagesIn, languageLabel, retryLines, settingsAccess } from "./leadsToCallLogic";

describe("givenToLine", () => {
  it("joins who holds the list and the leads nobody has", () => {
    expect(givenToLine({ given_to: [{ caller_id: "a", name: "Priya", count: 8 }, { caller_id: "b", name: "Karthik", count: 4 }], unassigned: 3 }))
      .toBe("Priya 8 · Karthik 4 · Not given yet 3");
  });
  it("handles only unassigned, only given, and empty", () => {
    expect(givenToLine({ given_to: [], unassigned: 3 })).toBe("Not given yet 3");
    expect(givenToLine({ given_to: [{ caller_id: "a", name: "Priya", count: 1 }], unassigned: 0 })).toBe("Priya 1");
    expect(givenToLine({ given_to: [], unassigned: 0 })).toBe("Nobody has any");
  });
});

describe("filterByLanguage", () => {
  const rows = [{ language: "tamil" }, { language: "Any" }, { language: "hindi" }, { language: "tamil" }];
  it("Any keeps every row", () => {
    expect(filterByLanguage(rows, "Any")).toHaveLength(4);
  });
  it("a language keeps only that language", () => {
    expect(filterByLanguage(rows, "tamil")).toHaveLength(2);
    expect(filterByLanguage(rows, "telugu")).toHaveLength(0);
  });
});

describe("languagesIn", () => {
  it("is Any first, then the languages present, sorted", () => {
    expect(languagesIn([{ language: "tamil" }, { language: "Any" }, { language: "hindi" }, { language: "tamil" }])).toEqual(["Any", "hindi", "tamil"]);
    expect(languagesIn([])).toEqual(["Any"]);
  });
});

describe("labels", () => {
  it("reads kinds, counts and languages in plain words", () => {
    expect(kindLabel("upload")).toBe("Upload");
    expect(kindLabel("fills_itself")).toBe("Fills itself");
    expect(countLabel(1)).toBe("1 lead");
    expect(countLabel(0)).toBe("0 leads");
    expect(languageLabel("tamil")).toBe("Tamil");
  });
});

describe("settingsAccess", () => {
  it("owners and settings.manage may change; settings.view only reads; others see nothing", () => {
    expect(settingsAccess("owner", [])).toEqual({ view: true, edit: true });
    expect(settingsAccess("caller", ["settings.manage"])).toEqual({ view: true, edit: true });
    expect(settingsAccess("caller", ["settings.view"])).toEqual({ view: true, edit: false });
    expect(settingsAccess("caller", ["team.manage"])).toEqual({ view: false, edit: false });
  });
});

describe("retryLines", () => {
  it("adds the tries line from the config", () => {
    expect(retryLines(4)).toContain("Up to 4 tries for one lead.");
    expect(retryLines(undefined)).toHaveLength(3);
  });
});
