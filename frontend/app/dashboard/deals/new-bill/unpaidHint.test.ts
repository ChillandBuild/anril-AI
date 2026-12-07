import { describe, expect, it } from "vitest";
import {
  billPayTotal, isPreviousBalanceRefusal, previousBalanceProblem, previousBalanceText, unpaidHintAction, unpaidHintLine, unpaidHintText,
} from "./unpaidHint";

describe("New bill unpaid hint", () => {
  it("says 1 unpaid order, then 2 unpaid orders", () => {
    expect(unpaidHintText(1)).toBe("1 unpaid order");
    expect(unpaidHintText(2)).toBe("2 unpaid orders");
  });

  it("offers one order's balance to add, and only opens two or more (P77)", () => {
    expect(`${unpaidHintLine(1, 630000)} · Add to this bill`).toBe("1 unpaid order · Balance ₹6,300 · Add to this bill");
    expect(unpaidHintAction(1, 630000)).toBe("add");
    expect(`${unpaidHintLine(2, 630000)} · Open the latest`).toBe("2 unpaid orders · Open the latest");
    expect(unpaidHintAction(2, 630000)).toBe("open");
    expect(unpaidHintAction(1, 0)).toBe("open"); // an older server without the amount: link only, as before
    expect(unpaidHintLine(1, undefined)).toBe("1 unpaid order");
  });

  it("names the added line", () => {
    expect(previousBalanceText({ label: "D-1038", paise: 630000 })).toBe("Previous balance · order D-1038 ₹6,300");
  });
});

describe("old balance outcomes (P77 fix round 1)", () => {
  it("shows the server's reason when the old balance wasn't taken, and nothing when it was", () => {
    const giveBack = "D-1038 was already paid. You took ₹6,300 for it on this bill: give it back.";
    expect(previousBalanceProblem({ status: "failed", reason: giveBack })).toBe(giveBack);
    expect(previousBalanceProblem({ status: "settled" })).toBeNull();
    expect(previousBalanceProblem({ status: "already" })).toBeNull();
    expect(previousBalanceProblem(undefined)).toBeNull();
  });

  it("knows a refusal caused by the old balance, so the row comes off and the customer is looked up again", () => {
    expect(isPreviousBalanceRefusal("The balance of D-1038 is now ₹5,000. Add it again to use the new amount.")).toBe(true);
    expect(isPreviousBalanceRefusal("D-1038 is already paid. Take it off this bill.")).toBe(true);
    expect(isPreviousBalanceRefusal("That GSTIN doesn't look right (15 letters and numbers)")).toBe(false);
  });
});

describe("billPayTotal", () => {
  it("adds the previous balance to what they pay now", () => {
    expect(billPayTotal(500000, { paise: 630000 })).toBe(1130000);
    expect(billPayTotal(500000, null)).toBe(500000);
  });
});
