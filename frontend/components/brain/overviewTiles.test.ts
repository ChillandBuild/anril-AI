import { describe, expect, it } from "vitest";
import type { ReportCard } from "@/lib/aiSetupApi";
import { changeLabel, missingLinks, overviewTiles } from "./overviewTiles";

function report(over: Partial<ReportCard> = {}): ReportCard {
  return {
    period: { days: 7, from: "2026-11-30", to: "2026-12-07" },
    chats: 40,
    handled_alone: 29,
    handled_alone_pct: 82,
    passed_to_person: 11,
    wrong_answers: 3,
    revenue_from_ai_paise: 1840000,
    fix_these: [],
    ...over,
  };
}

describe("overviewTiles", () => {
  it("four tiles with money", () => {
    const tiles = overviewTiles(report(), true);
    expect(tiles.map((t) => t.value)).toEqual(["82%", "11", "3", "₹18,400"]);
    expect(tiles).toHaveLength(4);
  });
  it("money hidden without permission", () => {
    expect(overviewTiles(report(), false)).toHaveLength(3);
  });
  it("money hidden when null", () => {
    expect(overviewTiles(report({ revenue_from_ai_paise: undefined }), true)).toHaveLength(3);
  });
  it("no chats shows dash", () => {
    expect(overviewTiles(report({ chats: 0, handled_alone_pct: null }), true)[0].value).toBe("—");
  });
  it("null report gives empty list", () => {
    expect(overviewTiles(null, true)).toEqual([]);
  });
});

describe("missingLinks", () => {
  it("uses missing_items tabs", () => {
    const links = missingLinks({
      missing: ["A", "B"],
      missing_items: [
        { key: "about", label: "About", tab: "description" },
        { key: "prices", label: "Prices", tab: "documents" },
      ],
    });
    expect(links).toEqual([
      { label: "About", href: "/dashboard/knowledge?tab=description" },
      { label: "Prices", href: "/dashboard/knowledge?tab=documents" },
    ]);
  });
  it("falls back to labels with description tab", () => {
    expect(missingLinks({ missing: ["Prices"] })).toEqual([{ label: "Prices", href: "/dashboard/knowledge?tab=description" }]);
  });
  it("empty gives empty list", () => {
    expect(missingLinks({ missing: [], missing_items: [] })).toEqual([]);
    expect(missingLinks({ missing: [] })).toEqual([]);
  });
  it("first link drives Fix now", () => {
    const links = missingLinks({ missing: ["Prices"], missing_items: [{ key: "prices", label: "Prices", tab: "documents" }] });
    expect(links[0].href).toBe("/dashboard/knowledge?tab=documents");
  });
});

describe("changeLabel", () => {
  it("maps the known reasons", () => {
    expect(changeLabel("upload")).toBe("File uploaded");
    expect(changeLabel("delete_document")).toBe("File removed");
    expect(changeLabel("restore")).toBe("Earlier version restored");
  });
  it("humanizes an unknown reason", () => {
    expect(changeLabel("some_new_reason")).toBe("Some new reason");
  });
  it("null or empty means a description edit", () => {
    expect(changeLabel(null)).toBe("Description edited");
    expect(changeLabel("")).toBe("Description edited");
  });
});
