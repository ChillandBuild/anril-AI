import { describe, expect, it } from "vitest";
import {
  OPERATOR_NAV_GROUPS, VALID_SECTIONS, groupStartsOpen, policyScreenEnabled, sectionFromUrl, visibleOperatorNavGroups,
} from "./nav";

// Every section address that worked before the sidebar was grouped. Saved links and alert links use them.
const OLD_OPERATOR_KEYS = [
  "modules", "brain", "config", "entitlements", "private-send", "token-usage",
  "health", "management", "data-ops", "audit-logs", "delete-client",
];
const OLD_PRODUCT_KEYS = [
  "overview", "conversations", "segments", "inbound", "outbound", "templates", "numbers",
  "knowledge", "analytics", "team", "roles", "tc-upload", "tc-dialer", "tc-scheduled", "tc-notes",
];
const groupKeys = OPERATOR_NAV_GROUPS.flatMap((g) => g.items.map((i) => i.key));
const danger = OPERATOR_NAV_GROUPS.filter((g) => g.tone === "danger");

describe("client sidebar groups", () => {
  it("keeps every old admin page exactly once, and adds only Suspend and AI & Memory Policy", () => {
    expect([...groupKeys].sort()).toEqual([...OLD_OPERATOR_KEYS, "suspend", "ai-policy"].sort());
  });

  it("puts data ops, suspend and delete in the one danger group, closed at first", () => {
    expect(danger).toHaveLength(1);
    expect(danger[0].items.map((i) => i.key)).toEqual(["data-ops", "suspend", "delete-client"]);
    expect(danger[0].collapsed).toBe(true);
  });

  it("every old address still opens, and nothing is listed twice", () => {
    expect([...VALID_SECTIONS].sort()).toEqual([...OLD_PRODUCT_KEYS, ...OLD_OPERATOR_KEYS, "suspend", "ai-policy"].sort());
    expect(new Set(VALID_SECTIONS).size).toBe(VALID_SECTIONS.length);
  });

  it("the danger group opens by itself only when its page is the one showing", () => {
    expect(groupStartsOpen(danger[0], "modules")).toBe(false);
    expect(groupStartsOpen(danger[0], "delete-client")).toBe(true);
    for (const g of OPERATOR_NAV_GROUPS.filter((x) => !x.collapsed)) expect(groupStartsOpen(g, "overview")).toBe(true);
  });

  it("an unknown or missing address falls back to the overview", () => {
    expect(sectionFromUrl("config")).toBe("config");
    expect(sectionFromUrl("nope")).toBe("overview");
    expect(sectionFromUrl(null)).toBe("overview");
  });
});

describe("AI & Memory Policy screen flag", () => {
  it("is hidden from the sidebar and its address with the flag off (the production default)", () => {
    expect(policyScreenEnabled(undefined)).toBe(false);
    const keys = visibleOperatorNavGroups(false).flatMap((g) => g.items.map((i) => i.key));
    expect(keys).not.toContain("ai-policy");
    expect(keys).toHaveLength(OLD_OPERATOR_KEYS.length + 1);   // every other admin page still there
    expect(sectionFromUrl("ai-policy", false)).toBe("overview");
  });

  it("appears when the build switches it on", () => {
    expect(policyScreenEnabled("1")).toBe(true);
    expect(visibleOperatorNavGroups(true).flatMap((g) => g.items.map((i) => i.key))).toContain("ai-policy");
    expect(sectionFromUrl("ai-policy", true)).toBe("ai-policy");
  });
});
