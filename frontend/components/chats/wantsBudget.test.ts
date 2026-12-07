import { describe, expect, it } from "vitest";
import { wantsBudgetLine } from "./wantsBudget";

describe("wantsBudgetLine", () => {
  it("joins wants and budget", () => {
    expect(wantsBudgetLine({ wants: "Bridal saree", budget: "₹15,000" })).toBe("Bridal saree · ₹15,000");
  });
  it("shows just one when the other is missing or blank", () => {
    expect(wantsBudgetLine({ wants: " ", budget: "₹15,000" })).toBe("₹15,000");
    expect(wantsBudgetLine({ wants: "Bridal saree" })).toBe("Bridal saree");
  });
  it("is empty with no details", () => {
    expect(wantsBudgetLine(null)).toBe("");
    expect(wantsBudgetLine({ wants: { x: 1 } })).toBe("");
  });
});
