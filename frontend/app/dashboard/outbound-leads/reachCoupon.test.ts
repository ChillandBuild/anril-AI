import { describe, expect, it } from "vitest";
import { blankLabel, couponProblem, mappingToSend, sendableCoupons, withoutCouponBlanks } from "./reachCoupon";

const PUT_IT_IN = "Put the code in the message: use Coupon code or Offer link for a blank, or pick No coupon";

describe("a coupon in a broadcast", () => {
  it("a group audience sends only the coupon blanks; a list sends its whole mapping", () => {
    expect(mappingToSend(["Name", "@coupon_code", "@offer_link"], true)).toEqual(["", "@coupon_code", "@offer_link"]);
    expect(mappingToSend(["Name", "@coupon_code"], false)).toEqual(["Name", "@coupon_code"]);
    expect(mappingToSend(["Name"], true)).toEqual([]);
  });
  it("taking the coupon away clears its blanks, and a blank without a coupon is refused in the server's words", () => {
    expect(withoutCouponBlanks(["Name", "@offer_link"])).toEqual(["Name", ""]);
    expect(couponProblem(["@coupon_code"], "")).toBe("Pick a coupon for the Coupon code and Offer link blanks");
    expect(couponProblem(["@coupon_code"], "c1")).toBeNull();
    expect(couponProblem(["Name"], "")).toBeNull();
    // A picked code no blank uses would be recorded as sent without being in the message.
    expect(couponProblem([], "c1")).toBe(PUT_IT_IN);
    expect(couponProblem(["Name"], "c1")).toBe(PUT_IT_IN);
  });
  it("only codes that are on and not ended can be picked, and blanks read as words", () => {
    const now = new Date("2026-12-20T10:00:00Z");
    const c = (id: string, enabled: boolean, ends: string) => ({ id, code: id.toUpperCase(), enabled, ends_at: ends });
    expect(sendableCoupons([c("a", true, "2026-12-25T00:00:00Z"), c("b", false, "2026-12-25T00:00:00Z"),
      c("x", true, "2026-12-19T00:00:00Z")], now).map((x) => x.id)).toEqual(["a"]);
    expect([blankLabel("@coupon_code"), blankLabel("@offer_link"), blankLabel("City")]).toEqual(["Coupon code", "Offer link", "City"]);
  });
});
