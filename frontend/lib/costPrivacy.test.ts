import { describe, expect, it } from "vitest";
import { OWNER_ONLY_TEXT, amountOrDash, costTextOf, costsWereHidden, downloadErrorText, isAmount } from "./costPrivacy";

const fmt = (p: number) => `₹${p / 100}`;

describe("isAmount / amountOrDash", () => {
  it("formats a real amount, including 0 and negatives", () => {
    expect(amountOrDash(48000, fmt)).toBe("₹480");
    expect(amountOrDash(0, fmt)).toBe("₹0");
    expect(amountOrDash(-500, fmt)).toBe("₹-5");
  });

  it("shows a dash, never ₹0 or NaN, when the key was left out", () => {
    expect(amountOrDash(undefined, fmt)).toBe("—");
    expect(amountOrDash(null, fmt)).toBe("—");
    expect(amountOrDash(Number.NaN, fmt)).toBe("—");
    expect(amountOrDash("480", fmt)).toBe("—");
    expect(isAmount(undefined)).toBe(false);
    expect(isAmount(12)).toBe(true);
  });
});

describe("costTextOf", () => {
  it("puts a saved cost back in the box, or leaves it empty", () => {
    expect(costTextOf(48050)).toBe("480.5");
    expect(costTextOf(0)).toBe("0");
    expect(costTextOf(undefined)).toBe("");
    expect(costTextOf(null)).toBe("");
  });
});

describe("costsWereHidden", () => {
  it("reads costs_hidden or profit_hidden", () => {
    expect(costsWereHidden({ costs_hidden: true })).toBe(true);
    expect(costsWereHidden({ profit_hidden: true })).toBe(true);
    expect(costsWereHidden({ costs_hidden: false })).toBe(false);
    expect(costsWereHidden({ total_paise: 100 })).toBe(false);
    expect(costsWereHidden(null)).toBe(false);
    expect(costsWereHidden(undefined)).toBe(false);
  });
});

describe("downloadErrorText", () => {
  it("says only the owner can see it on a 403", () => {
    expect(downloadErrorText(403, "Only the owner can see this.", "Try again.")).toBe(OWNER_ONLY_TEXT);
    expect(downloadErrorText(403, undefined, "Try again.")).toBe(OWNER_ONLY_TEXT);
    expect(downloadErrorText(403, "You don't have access to this.", "Try again.")).toBe("You don't have access to this.");
  });

  it("keeps the page's own words for other failures", () => {
    expect(downloadErrorText(500, "boom", "Couldn't download it. Try again.")).toBe("Couldn't download it. Try again.");
  });
});
