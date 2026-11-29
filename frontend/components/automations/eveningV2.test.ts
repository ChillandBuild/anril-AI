import { describe, expect, it } from "vitest";
import { v2Message } from "./EveningSummaryCard";

describe("v2Message", () => {
  it("says nothing before the new summary was sent", () => {
    expect(v2Message(null, null)).toBeNull();
    expect(v2Message(undefined, "old")).toBeNull();
  });
  it("says the old one keeps going only when the old one is what sends", () => {
    expect(v2Message("PENDING", "old")).toBe("New summary waiting for WhatsApp approval. The old one keeps going.");
    expect(v2Message("PENDING", null)).toBe("New summary waiting for WhatsApp approval.");
    expect(v2Message("REJECTED", "old")).toBe("WhatsApp said no to the new summary. The old one keeps going.");
    expect(v2Message("REJECTED", null)).toBe("WhatsApp said no to the new summary.");
  });
  it("follows what will actually send when the new one is approved", () => {
    expect(v2Message("APPROVED", "new")).toBe("Using the new summary.");
    expect(v2Message("APPROVED", null)).toBe("The new summary is approved but is not sending yet.");
  });
});
