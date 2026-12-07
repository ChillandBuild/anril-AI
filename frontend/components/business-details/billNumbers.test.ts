import { describe, expect, it } from "vitest";
import { EMPTY_BUSINESS_DETAILS } from "@/lib/businessDetailsApi";
import { previewCreditNoteNumber } from "./taxSplit";
import { businessDetailErrors, nextNumberProblem } from "./validate";

describe("nextNumberProblem", () => {
  it("accepts the current next number and anything above it", () => {
    expect(nextNumberProblem("bill", "1046", 1046)).toBeNull();
    expect(nextNumberProblem("bill", "1100", 1046)).toBeNull();
    expect(nextNumberProblem("bill", "1", 1)).toBeNull();
  });
  it("refuses a number already on a bill, with the server's words", () => {
    expect(nextNumberProblem("bill", "1045", 1046)).toBe("The next number must be more than 1045. 1045 is already on a bill.");
    expect(nextNumberProblem("credit_note", "3", 8)).toBe("The next number must be more than 7. 7 is already on a credit note.");
  });
  it("refuses blanks, zero and numbers past 999999", () => {
    expect(nextNumberProblem("bill", "", 1)).not.toBeNull();
    expect(nextNumberProblem("bill", "0", 1)).not.toBeNull();
    expect(nextNumberProblem("bill", "1000000", 1)).not.toBeNull();
  });
});

describe("credit note numbers", () => {
  it("read with the full year and fall back to CN", () => {
    expect(previewCreditNoteNumber("rn", "2026-27", 20)).toBe("RN/2026-27/0020");
    expect(previewCreditNoteNumber("", "2026-27", 1)).toBe("CN/2026-27/0001");
  });
  it("need a different prefix from bills", () => {
    const d = { ...EMPTY_BUSINESS_DETAILS, bill_prefix: "DS", credit_note_prefix: "DS" };
    expect(businessDetailErrors(d).credit_note_prefix).toBeTruthy();
    expect(businessDetailErrors({ ...d, credit_note_prefix: "CN" })).toEqual({});
  });
  // Matches the server's `touched` check (services/business_details.py clean_update): a clash already saved
  // only blocks Save when one of the two prefixes changes in this edit.
  it("let an existing CN bill prefix save its address", () => {
    const saved = { ...EMPTY_BUSINESS_DETAILS, bill_prefix: "CN", credit_note_prefix: "CN" };
    expect(businessDetailErrors({ ...saved, address: "12 Main Road" }, saved)).toEqual({});
    expect(businessDetailErrors({ ...saved, bill_prefix: "cn ", address: "12 Main Road" }, saved)).toEqual({});
  });
  it("refuse changing either prefix to clash", () => {
    const saved = { ...EMPTY_BUSINESS_DETAILS, bill_prefix: "DS", credit_note_prefix: "CN" };
    expect(businessDetailErrors({ ...saved, bill_prefix: "CN" }, saved).credit_note_prefix).toBeTruthy();
    expect(businessDetailErrors({ ...saved, credit_note_prefix: "DS" }, saved).credit_note_prefix).toBeTruthy();
    expect(businessDetailErrors({ ...saved, credit_note_prefix: "" , bill_prefix: "CN" }, saved).credit_note_prefix).toBeTruthy();
  });
});
