import { describe, expect, it } from "vitest";
import * as edit from "./packageNodeEdits";
import type { IntakePackage } from "./packageNodeEdits";
import { toSellConfig } from "./sellConfig";

const LABEL = "line-1";
const top = (): IntakePackage => ({
  key: "gold", name: "Gold", amount_paise: 50000, description: "d", active: true, business_line_id: LABEL,
  options: [{ key: "opt", name: "Opt", amount_paise: 100, description: "", active: true }],
  addons: [{ key: "ad", name: "Ad", amount_paise: 100, description: "", active: true }],
});
const KEYS = new Set(["gold", "opt", "ad"]);

describe("every package edit keeps a top-level package's business label", () => {
  const cases: [string, (n: IntakePackage) => IntakePackage][] = [
    ["commitName", (n) => edit.commitName(n, "Gold plus", KEYS)],
    ["setName", (n) => edit.setName(n, "Gold plus")],
    ["setPriceRupees", (n) => edit.setPriceRupees(n, 999)],
    ["setActive", (n) => edit.setActive(n, false)],
    ["setDescription", (n) => edit.setDescription(n, "more")],
    ["setButtonLabel", (n) => edit.setButtonLabel(n, "Buy")],
    ["addSubPackage", (n) => edit.addSubPackage(n, KEYS)],
    ["updateOption", (n) => edit.updateOption(n, 0, { ...n.options![0], name: "X" })],
    ["removeOption", (n) => edit.removeOption(n, 0)],
    ["addAddon", (n) => edit.addAddon(n, KEYS)],
    ["updateAddon", (n) => edit.updateAddon(n, 0, { name: "Y" })],
    ["removeAddon", (n) => edit.removeAddon(n, 0)],
  ];
  it.each(cases)("%s", (_name, run) => {
    expect(run(top()).business_line_id).toBe(LABEL);
  });

  it("each edit really changes something (so the checks above are not vacuous)", () => {
    expect(edit.commitName(top(), "Gold plus", KEYS).key).toBe("gold_plus");
    expect(edit.addSubPackage(top(), KEYS).options).toHaveLength(2);
    expect(edit.removeAddon(top(), 0).addons).toBeUndefined();
  });
});

describe("setPackageLine", () => {
  it("sets, changes and clears the label", () => {
    const p = { ...top(), business_line_id: undefined };
    const set = edit.setPackageLine(p, "line-1");
    expect(set.business_line_id).toBe("line-1");
    expect(edit.setPackageLine(set, "line-2").business_line_id).toBe("line-2");
    expect("business_line_id" in edit.setPackageLine(set, null)).toBe(false);
  });
});

describe("load -> edit -> save", () => {
  it("a loaded label survives an edit that did not touch it, all the way to the save body", () => {
    const loaded = toSellConfig({ enabled: true, packages: [top()] });
    expect(loaded.packages[0].business_line_id).toBe(LABEL);
    const edited = { ...loaded, packages: [edit.setDescription(edit.commitName(loaded.packages[0], "Gold 2", KEYS), "new")] };
    const body = JSON.parse(JSON.stringify(edited));
    expect(body.packages[0].business_line_id).toBe(LABEL);
  });
});
