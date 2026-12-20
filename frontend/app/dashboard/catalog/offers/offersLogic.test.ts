import { describe, expect, it } from "vitest";
import { couponBody, couponDraftFrom, couponWords, firstCouponProblem, firstSaleProblem, newCouponDraft, newSaleDraft,
  saleBody, saleDraftFrom, toLocalInput } from "./offersLogic";

const START = "2026-12-20T10:00";
const END = "2026-12-25T22:00";

describe("sales", () => {
  it("a sale saves its name, % and items with the times in ISO", () => {
    const d = { ...newSaleDraft(), name: "  Diwali  ", pct: "20", items: ["a", "b"], starts: START, ends: END };
    expect(firstSaleProblem(d)).toBeNull();
    const b = saleBody(d);
    expect([b.name, b.pct, b.item_ids, b.enabled]).toEqual(["Diwali", 20, ["a", "b"], true]);
    expect(new Date(b.starts_at).getTime()).toBe(new Date(START).getTime());
  });
  it("refuses what the server refuses, in its words", () => {
    const ok = { ...newSaleDraft(), name: "Diwali", pct: "20", items: ["a"], starts: START, ends: END };
    expect(firstSaleProblem({ ...ok, name: " " })).toBe("Give the sale a name (up to 60 letters)");
    expect(firstSaleProblem({ ...ok, pct: "95" })).toBe("Pick a % from 1 to 90");
    expect(firstSaleProblem({ ...ok, items: [] })).toBe("Pick at least one item");
    expect(firstSaleProblem({ ...ok, ends: "" })).toBe("Pick a start and an end");
    expect(firstSaleProblem({ ...ok, ends: START })).toBe("The end must be after the start");
  });
  it("editing opens the saved sale", () => {
    const d = saleDraftFrom({ id: "s1", name: "Diwali", pct: 20, item_ids: ["a"], starts_at: new Date(START).toISOString(),
      ends_at: new Date(END).toISOString(), enabled: false, live: false, clashes: [] });
    expect([d.name, d.pct, d.items, d.starts, d.ends, d.enabled]).toEqual(["Diwali", "20", ["a"], START, END, false]);
    expect(toLocalInput(new Date(START).toISOString())).toBe(START);
  });
});

describe("coupons", () => {
  const ok = { ...newCouponDraft(), code: " diwali10 ", value: "10", starts: START, ends: END };
  it("a % code saves upper-cased, rupees go in as paise, empty uses means no cap, no items means every item", () => {
    const b = couponBody({ ...ok, minOrder: "500" });
    expect([b.code, b.kind, b.value, b.min_order_paise, b.max_uses, b.item_ids, b.once_per_customer])
      .toEqual(["DIWALI10", "pct", 10, 50000, null, null, true]);
    const f = couponBody({ ...ok, kind: "flat", value: "150", maxUses: "100", items: ["a"], oncePerCustomer: false });
    expect([f.value, f.max_uses, f.item_ids, f.once_per_customer]).toEqual([15000, 100, ["a"], false]);
  });
  it("refuses what the server refuses, in its words", () => {
    expect(firstCouponProblem({ ...ok, code: "DI-WALI" })).toBe("A code is 3 to 20 letters or numbers (no spaces)");
    expect(firstCouponProblem({ ...ok, value: "95" })).toBe("Pick a % from 1 to 90");
    expect(firstCouponProblem({ ...ok, kind: "flat", value: "0" })).toBe("Pick how many rupees off");
    expect(firstCouponProblem({ ...ok, maxUses: "0" })).toBe("Uses must be 1 or more, or left empty");
    expect(firstCouponProblem({ ...ok, ends: START })).toBe("The end must be after the start");
    expect(firstCouponProblem(ok)).toBeNull();
  });
  it("says the rules in plain words and opens a saved code", () => {
    const row = { id: "c1", code: "DIWALI10", kind: "flat" as const, value: 15000, min_order_paise: 100000, max_uses: 50,
      once_per_customer: true, item_ids: null, starts_at: new Date(START).toISOString(), ends_at: new Date(END).toISOString(),
      enabled: true, uses: 3, sent: 40, live: true };
    expect(couponWords(row)).toBe("₹150 off · orders of ₹1,000+ · once per customer · 3 of 50 used");
    expect(couponWords({ ...row, kind: "pct", value: 10, min_order_paise: 0, max_uses: null, once_per_customer: false,
      item_ids: ["a", "b"] })).toBe("10% off · 2 items · 3 used");
    const d = couponDraftFrom(row);
    expect([d.kind, d.value, d.minOrder, d.maxUses]).toEqual(["flat", "150", "1000", "50"]);
  });
});
