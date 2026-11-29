import { describe, expect, it } from "vitest";
import { expiryTone } from "./expiry";

const today = new Date(2026, 10, 29);

describe("expiryTone", () => {
  it("is soon inside 6 months", () => expect(expiryTone("2027-05-01", today)).toBe("soon"));
  it("is ok after 6 months", () => expect(expiryTone("2027-06-30", today)).toBe("ok"));
  it("is expired in the past", () => expect(expiryTone("2026-11-01", today)).toBe("expired"));
  it("is empty when blank", () => expect(expiryTone("", today)).toBe("empty"));
  it("today is not expired", () => expect(expiryTone("2026-11-29", today)).toBe("soon"));
});
