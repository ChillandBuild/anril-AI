import { describe, expect, it } from "vitest";
import {
  actionLabel, activityDetail, activitySentence, isHighlighted, isMoneyRow, ownerAlerted, quickFilters, typeOptions,
} from "@/lib/activityLog";

describe("activity log words", () => {
  it("names the new rows in plain words and leaves old ones as they are", () => {
    expect(actionLabel("order.refund")).toBe("Refund given");
    expect(actionLabel("auth.login")).toBe("Signed in");
    expect(actionLabel("team.member_created")).toBe("team.member_created");
  });

  it("flags money rows even without the server flag", () => {
    expect(isMoneyRow({ action: "order.discount", metadata: {} })).toBe(true);
    expect(isMoneyRow({ action: "auth.login", metadata: {}, money: false })).toBe(false);
    expect(isMoneyRow({ action: "team.member_created", metadata: {}, money: true })).toBe(true);
  });

  it("shows rupees on money rows only to people who may see money", () => {
    const refund = { action: "order.refund", metadata: { amount_paise: 150000, method: "cash", reason: "wrong size", order: "D-7" } };
    expect(activityDetail(refund, true)).toBe("₹1,500 · cash · wrong size · order D-7");
    expect(activityDetail(refund, false)).toBe("");
    const discount = { action: "order.discount", metadata: { discount_paise: 50000, subtotal_paise: 100000, kind: "bill" } };
    expect(activityDetail(discount, true)).toBe("₹500 off a ₹1,000 bill");
    const advance = { action: "order.advance_changed", metadata: { from_paise: 50000, to_paise: 30000 } };
    expect(activityDetail(advance, true)).toBe("₹500 to ₹300");
  });

  it("describes a login by address and device, and hides stray rupee keys from others", () => {
    expect(activityDetail({ action: "auth.login", metadata: { ip: "1.2.3.4", device: "Chrome" } }, false)).toBe("from 1.2.3.4 · Chrome");
    expect(activityDetail({ action: "team.member_updated", metadata: { name: "Ravi", fee_paise: 500 } }, false)).toBe("name: Ravi");
  });

  it("offers only the types the server allows", () => {
    expect(typeOptions(["team", "roles", "login"]).map((o) => o.value)).toEqual(["", "team", "roles", "login"]);
    expect(typeOptions(["team", "money"]).map((o) => o.value)).toEqual(["", "team", "money"]);
  });

  it("keeps a picked combination of types in the list", () => {
    const opts = typeOptions(["login", "downloads"], "login,downloads");
    expect(opts.map((o) => o.value)).toEqual(["", "login", "downloads", "login,downloads"]);
    expect(opts[3].label).toBe("Logins & downloads");
  });
});

describe("activity log wave 6: cash, downloads, prices, stock, lead moves", () => {
  const closed = (difference: number) => ({
    action: "day.closed", money: true,
    metadata: { opening_paise: 0, expected_paise: 50000, counted_paise: 50000 + difference, difference_paise: difference },
  });

  it("says how the day closed", () => {
    expect(activitySentence(closed(-20000), true)).toBe("Closed the day: Cash ₹200 short (counted ₹300, expected ₹500)");
    expect(activitySentence(closed(15000), true)).toBe("Closed the day: Cash ₹150 over (counted ₹650, expected ₹500)");
    expect(activitySentence(closed(0), true)).toBe("Closed the day: Cash matched");
  });

  it("highlights only a closing that did not match, and says the owner was alerted", () => {
    expect(isHighlighted(closed(-20000))).toBe(true);
    expect(ownerAlerted(closed(-20000))).toBe(true);
    expect(isHighlighted(closed(0))).toBe(false);
    expect(ownerAlerted(closed(0))).toBe(false);
    expect(isHighlighted({ action: "order.refund", metadata: {} })).toBe(true);
    expect(isHighlighted({ action: "catalog.price_changed", metadata: { from_paise: 1, to_paise: 2 } })).toBe(false);
    expect(ownerAlerted({ action: "order.refund", metadata: { difference_paise: 5 } })).toBe(false);
  });

  it("names price, stock, list and download rows in plain words", () => {
    const price = { action: "catalog.price_changed", metadata: { item_name: "Kurta", from_paise: 980000, to_paise: 1050000 } };
    expect(activitySentence(price, true)).toBe("Changed price: Kurta ₹9,800 → ₹10,500");
    const sized = { action: "catalog.price_changed", metadata: { item_name: "Kurta", variant: "M Red", from_paise: 100, to_paise: 150 } };
    expect(activitySentence(sized, true)).toBe("Changed price: Kurta (M Red) ₹1 → ₹1.50");
    expect(activitySentence({ action: "stock.corrected", metadata: { item_name: "Kurta", from: 5, to: 3, why: "Damaged" } }, false))
      .toBe("Corrected stock: Kurta 5 → 3 (Damaged)");
    expect(activitySentence({ action: "catalog.price_list", metadata: { updated: 3, new_items: 1 } }, true))
      .toBe("Updated prices from a list: 3 changed");
    expect(activitySentence({ action: "stock.count_finished", metadata: { changed: 4 } }, true)).toBe("Finished a stock count");
    expect(activitySentence({ action: "leads.download", metadata: { list: "Customers", rows: 12 } }, false))
      .toBe("Downloaded Customers (12 rows)");
    expect(activitySentence({ action: "leads.download", metadata: { list: "Customers", rows: 1 } }, false))
      .toBe("Downloaded Customers (1 row)");
  });

  it("shows the words without rupees when amounts are hidden", () => {
    const hidden = { action: "catalog.price_changed", metadata: { item_name: "Kurta" }, amounts_hidden: true };
    expect(activitySentence(hidden, true)).toBe("Changed price: Kurta");
    const count = { action: "stock.count_finished", metadata: { changed: 4, loss_paise: 30000, gain_paise: 1000 } };
    expect(activityDetail(count, true)).toBe("4 changed · ₹300 lost · ₹10 found");
    expect(activityDetail({ ...count, amounts_hidden: true }, true)).toBe("4 changed");
    expect(activityDetail(count, false)).toBe("4 changed");
    expect(activityDetail(closed(-20000), true)).toBe("");
  });

  it("says who leads were moved to and who got a call tip", () => {
    expect(activitySentence({ action: "leads.move", metadata: { moved: 5, to: [{ name: "Priya", count: 5 }] } }, true))
      .toBe("Moved 5 leads to Priya");
    expect(activitySentence({ action: "leads.move", metadata: { moved: 9, to: [{ name: "Priya", count: 5 }, { name: "Ravi", count: 4 }] } }, true))
      .toBe("Moved 9 leads to Priya, Ravi");
    expect(activitySentence({ action: "leads.move", metadata: { moved: 1, to: [] } }, true)).toBe("Moved 1 lead");
    expect(activitySentence({ action: "call.tip_shared", metadata: { caller_id: "c1", caller_name: "Priya" } }, true))
      .toBe("Shared a call tip with Priya");
    expect(activitySentence({ action: "call.tip_shared", metadata: { caller_id: "c1" } }, true)).toBe("Shared a call tip");
    expect(activityDetail({ action: "call.tip_shared", metadata: { caller_id: "c1", caller_name: "Priya" } }, true)).toBe("");
  });

  it("says which way the cost price switch was turned", () => {
    const row = (on: unknown) => ({ id: "c", action: "settings.cost_privacy", created_at: "2026-11-29T10:00:00Z", metadata: { on } });
    expect(activitySentence(row(true), true)).toBe("Turned on 'Only I can see cost price and profit'");
    expect(activitySentence(row(false), false)).toBe("Turned off 'Only I can see cost price and profit'");
    expect(activitySentence(row(undefined), true)).toBe("Changed 'Only I can see cost price and profit'");
  });
  it("falls back to the old label for other rows", () => {
    expect(activitySentence({ action: "auth.login", metadata: {} }, true)).toBe("Signed in");
    expect(activitySentence({ action: "team.member_created", metadata: {} }, true)).toBe("team.member_created");
  });

  it("offers quick filters only for the kinds the server allows", () => {
    expect(quickFilters(["team", "roles", "login", "downloads", "stock"]).map((f) => f.label))
      .toEqual(["Today", "Prices & stock", "Logins & downloads"]);
    expect(quickFilters(["team", "roles", "login", "downloads", "stock", "money"]).map((f) => f.type ?? "today"))
      .toEqual(["today", "money", "stock", "login,downloads"]);
    expect(quickFilters(["login"]).map((f) => f.type ?? "today")).toEqual(["today", "login"]);
  });
});
