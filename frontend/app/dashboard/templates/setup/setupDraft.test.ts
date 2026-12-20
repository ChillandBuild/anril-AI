import { describe, expect, it } from "vitest";
import type { SetupTemplate } from "@/lib/templateSetupApi";
import { draftProblem, initDraft, toSubmitItem } from "./setupDraft";

const loginCode: SetupTemplate = {
  key: "otp_code", group: "codes", title: "Login code (OTP)", purpose: "", feature: "otp", name: "anril_otp_code",
  category: "AUTHENTICATION", status: "MISSING", needed: true, new: false, variant_of: null, picked: null,
  own_page: false, fixed: true, rejection_reason: null,
  body: "{{1}} is your verification code. For your security, do not share this code.",
  examples: ["123456"], labels: ["Code"], buttons: ["Copy code"],
  header: { type: "NONE", text: "", source: "fixed", locked: true } as SetupTemplate["header"],
  footer: "This code expires in 10 minutes.", file_sources: ["fixed"], headers_allowed: false,
};

describe("a template whose words WhatsApp writes (the login code)", () => {
  it("is sent as its key alone", () => {
    expect(toSubmitItem(loginCode, initDraft(loginCode))).toEqual({ key: "otp_code" });
  });

  it("never blocks sending, though its wording starts on the code", () => {
    expect(draftProblem(loginCode, initDraft(loginCode))).toBe("");
  });

  it("is ticked when it is needed", () => {
    expect(initDraft(loginCode).selected).toBe(true);
  });
});
