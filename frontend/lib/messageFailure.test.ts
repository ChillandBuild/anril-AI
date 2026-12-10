import { describe, expect, it } from "vitest";
import { failedLabel, failedReason } from "./messageFailure";

describe("failedReason / failedLabel", () => {
  it("uses plain words for a known Meta code", () => {
    const msg = { delivery_error_code: 131026, delivery_error_title: "Message undeliverable" };
    expect(failedReason(msg)).toBe("WhatsApp couldn't deliver to this number. Check that it is on WhatsApp.");
    expect(failedLabel(msg)).toBe("Not delivered: WhatsApp couldn't deliver to this number. Check that it is on WhatsApp.");
  });

  it("falls back to the title for an unknown code", () => {
    const msg = { delivery_error_code: 999999, delivery_error_title: "  Something odd  " };
    expect(failedReason(msg)).toBe("Something odd");
    expect(failedLabel(msg)).toBe("Not delivered: Something odd");
  });

  it("says just Not delivered with no code and no title", () => {
    expect(failedReason({})).toBe("");
    expect(failedLabel({ delivery_error_code: null, delivery_error_title: "   " })).toBe("Not delivered");
  });
});
