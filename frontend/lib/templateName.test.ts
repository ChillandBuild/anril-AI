import { describe, expect, it } from "vitest";
import { friendlyTemplateName } from "./templateName";

describe("friendlyTemplateName", () => {
  it("names the type and the language", () => {
    expect(friendlyTemplateName("logintempletetamil_21_10_2026", "AUTHENTICATION", "ta")).toBe("Login code, Tamil");
    expect(friendlyTemplateName("diwali", "MARKETING", "en_US")).toBe("Offer, English");
    expect(friendlyTemplateName("order_update", "utility", "hi")).toBe("Update, Hindi");
  });
  it("drops an unknown language and keeps the code name when the type is unknown", () => {
    expect(friendlyTemplateName("x", "AUTHENTICATION", "xx")).toBe("Login code");
    expect(friendlyTemplateName("x", null, "ta")).toBe("x");
    expect(friendlyTemplateName(null, null, null)).toBe("—");
  });
});
