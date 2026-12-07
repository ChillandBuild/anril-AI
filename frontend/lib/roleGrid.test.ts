import { describe, expect, it } from "vitest";
import { costFootnote, gridColumns, gridFootnote, type GridRole } from "./roleGrid";

const rows = [{ key: "money", label: "See money" }, { key: "refund", label: "Refund / cancel" }];
const roles: GridRole[] = [
  { id: "a", name: "Manager", grid: { money: true, refund: true } },
  { id: "b", name: "Telecaller", grid: { money: true } },
];

describe("gridColumns", () => {
  it("puts the owner first, then the real roles in the order given", () => {
    const cols = gridColumns(roles, rows);
    expect(cols.map((c) => c.name)).toEqual(["Owner", "Manager", "Telecaller"]);
    expect(cols[0].can).toEqual({ money: true, refund: true });
    expect(cols[2].can).toEqual({ money: true, refund: false });
  });
  it("is stable and never doubles the owner", () => {
    const withOwner = [{ id: "o", name: "Owner", slug: "owner" }, ...roles];
    expect(gridColumns(withOwner, rows).map((c) => c.id)).toEqual(["owner", "a", "b"]);
    expect(gridColumns(roles, rows)).toEqual(gridColumns(roles, rows));
  });
  it("keeps a custom role that is only named Owner as its own column", () => {
    const cols = gridColumns([{ id: "c", name: "Owner", slug: null, grid: { money: true } }], rows);
    expect(cols.map((c) => c.id)).toEqual(["owner", "c"]);
    expect(cols[1].can).toEqual({ money: true, refund: false });
  });
  it("treats a missing grid as no", () => {
    expect(gridColumns([{ id: "x", name: "Helper" }], rows)[1].can).toEqual({ money: false, refund: false });
  });
});

describe("gridFootnote", () => {
  it("only names roles that exist", () => {
    expect(gridFootnote([{ id: "x", name: "Manager" }])).toBe("");
    expect(gridFootnote(roles)).toBe("Telecallers' call lists show only their own calls.");
    expect(gridFootnote([...roles, { id: "t", name: "Team leader" }])).toBe(
      "Team leader = staff + sees their telecallers. Telecallers' call lists show only their own calls.");
  });
});

describe("costFootnote", () => {
  it("says nothing while the owner's switch is off", () => {
    expect(costFootnote(false, true)).toBe("");
    expect(costFootnote(false, false)).toBe("");
  });
  it("tells the owner only they see cost price and profit", () => {
    expect(costFootnote(true, true)).toBe("Cost price and profit: only you (Settings › Target & profit).");
  });
  it("names the owner for anyone else who can open this page", () => {
    expect(costFootnote(true, false)).toBe("Cost price and profit: only the owner (Settings › Target & profit).");
  });
});
