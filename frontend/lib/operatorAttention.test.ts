import { describe, expect, it } from "vitest";
import { ATTENTION_HREFS, attentionBadge, attentionHref, isKnownAttentionHref, type AttentionCounts, type AttentionItem } from "./operatorAttention";

const zero: AttentionCounts = { alerts_critical: 0, alerts_warning: 0, subscription_requests: 0, password_help: 0, sms_credits: 0, setup_help: 0 };

describe("operator Needs attention", () => {
  it("every request kind links to an existing operator page", () => {
    for (const href of Object.values(ATTENTION_HREFS)) {
      expect(href.startsWith("/operator")).toBe(true);
      expect(isKnownAttentionHref(href)).toBe(true);
    }
  });

  it("SMS credit asks open the card on Needs attention; setup help opens Clients; a stray link goes home", () => {
    const item = (kind: AttentionItem["kind"], href: string): AttentionItem =>
      ({ kind, severity: "request", title: "", detail: "", tenant_id: null, tenant_name: null, created_at: null, href });
    expect(attentionHref(item("sms_credits", "/operator"))).toBe("/operator/attention#sms-credits");
    expect(attentionHref(item("setup_help", "/operator"))).toBe("/operator/clients");
    expect(attentionHref(item("alert", "/operator/client/t1"))).toBe("/operator/client/t1");
    expect(attentionHref(item("alert", "https://evil.example"))).toBe("/operator");
  });

  it("accepts a client page link from an alert and rejects anything outside the console", () => {
    expect(isKnownAttentionHref("/operator/client/abc")).toBe(true);
    expect(isKnownAttentionHref("/developer/schedulers")).toBe(true); // failing jobs live in the Developer console
    expect(isKnownAttentionHref("/developer/logs")).toBe(false);
    expect(isKnownAttentionHref("https://evil.example/operator")).toBe(false);
    expect(isKnownAttentionHref("//evil.example")).toBe(false);
    expect(isKnownAttentionHref("/dashboard")).toBe(false);
  });

  it("badge shows the sum of everything waiting, and is hidden at zero", () => {
    expect(attentionBadge(zero)).toBeNull();
    expect(attentionBadge({ ...zero, alerts_critical: 2, subscription_requests: 3, password_help: 1 })).toBe("6");
    expect(attentionBadge({ ...zero, setup_help: 120 })).toBe("99+");
  });
});
