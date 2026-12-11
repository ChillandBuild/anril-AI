import { describe, expect, it } from "vitest";
import { handoverReasonDetails, handoverReasonLabel } from "./handoverReason";

describe("handoverReasonLabel", () => {
  it("maps the fixed reasons", () => {
    expect(handoverReasonLabel("User requested a human agent")).toBe("Wants a person");
    expect(handoverReasonLabel("Paid twice: refund needed")).toBe("Says they paid / refund");
    expect(handoverReasonLabel("Anril had no answer for the customer twice in a row")).toBe("No answer twice");
    expect(handoverReasonLabel("Customer is angry or complaining")).toBe("Angry or upset");
    expect(handoverReasonLabel("AI failed to generate a response")).toBe("Anril AI couldn't reply");
  });
  it("catches free-text partnership and job asks", () => {
    expect(handoverReasonLabel("I cannot handle recruitment queries")).toBe("Partnership / job request");
  });
  it("falls back", () => {
    expect(handoverReasonLabel("Something odd")).toBe("Needs a person");
    expect(handoverReasonLabel(null)).toBe("Needs a person");
  });
  it("keeps the original text as details unless it equals the label", () => {
    expect(handoverReasonDetails("Something odd")).toBe("Something odd");
    expect(handoverReasonDetails("Big or bulk order")).toBeNull();
  });
});

describe("handover reason wording", () => {
  it("never maps or shows the old name Aira", async () => {
    const { readFileSync } = await import("node:fs");
    const { fileURLToPath } = await import("node:url");
    const source = readFileSync(fileURLToPath(new URL("./handoverReason.ts", import.meta.url)), "utf8");
    expect(source).not.toMatch(/\bAira\b/);
  });
});
