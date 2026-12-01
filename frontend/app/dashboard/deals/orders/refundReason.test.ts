import { describe, expect, it } from "vitest";
import { refundReason } from "./refundReason";

describe("refundReason", () => {
  it("asks to pick a reason when none is picked", () => {
    expect(refundReason("", "")).toEqual({ why: "", error: "Pick why" });
  });
  it("asks to type the reason when Other is picked and the box is empty", () => {
    expect(refundReason("Other", "  ")).toEqual({ why: "", error: "You picked Other: type the reason in the box" });
  });
  it("uses the typed text for Other", () => {
    expect(refundReason("Other", " Shop closed ")).toEqual({ why: "Shop closed", error: null });
  });
  it("uses the picked reason as is", () => {
    expect(refundReason("Damaged", "")).toEqual({ why: "Damaged", error: null });
  });
});
