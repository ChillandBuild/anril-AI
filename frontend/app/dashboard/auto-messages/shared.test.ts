import { describe, expect, it } from "vitest";
import { reasonText } from "./shared";

describe("reasonText", () => {
  it("names Meta's payment block (131042) in plain words", () => {
    // The webhook stores Meta's later failure in this shape (10 Dec 2026, form_lead_hello).
    const reason = '{"code": 131042, "message": "Business eligibility payment issue"}';
    expect(reasonText("failed", reason)).toBe("A payment problem on your Meta account");
  });

  it("still falls back to Meta's own words for an unknown code", () => {
    expect(reasonText("failed", '{"code": 999, "message": "Something odd"}')).toBe("WhatsApp refused it: Something odd");
  });
});
