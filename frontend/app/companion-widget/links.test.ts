import { describe, expect, it } from "vitest";
import { splitLinks } from "./links";

describe("splitLinks", () => {
  it("finds a link and leaves the full stop outside it", () => {
    expect(splitLinks("Ask here: https://www.anrilaitech.com/free-ai-website-audit.")).toEqual([
      { text: "Ask here: " },
      { text: "https://www.anrilaitech.com/free-ai-website-audit", href: "https://www.anrilaitech.com/free-ai-website-audit" },
      { text: "." },
    ]);
  });
  it("keeps plain text whole", () => expect(splitLinks("Plans start from ₹999/month")).toEqual([{ text: "Plans start from ₹999/month" }]));
  it("never links anything but http and https", () => {
    for (const bad of ["javascript:alert(1)", "data:text/html,x", "ftp://a.com"]) expect(splitLinks(bad).some((p) => p.href)).toBe(false);
  });
  it.each([
    ["**https://a.com/pricing**", "https://a.com/pricing"],
    ["`https://a.com/x`", "https://a.com/x"],
    ["_https://a.com/x_", "https://a.com/x"],
    ["[https://a.com](https://a.com)", "https://a.com"],
    ["https://a.com/pricing-ல பாருங்க", "https://a.com/pricing"],
    ["https://en.wikipedia.org/wiki/Chat_(software)", "https://en.wikipedia.org/wiki/Chat_(software)"],
    ["(see https://a.com/a_(b)).", "https://a.com/a_(b)"],
    ["https://youtu.be/dQw4w9WgX_- வீடியோ", "https://youtu.be/dQw4w9WgX_-"],
    ["https://a.com/snake_case?q=1&r=%20#top", "https://a.com/snake_case?q=1&r=%20#top"],
  ])("opens the right address in %s", (message, href) => {
    const parts = splitLinks(message);
    expect(parts.find((p) => p.href)?.href).toBe(href);
    expect(parts.map((p) => p.text).join("")).toBe(message);
  });
  it("handles two links and brackets", () => {
    expect(splitLinks("(https://a.com) https://b.com/x?y=1").filter((p) => p.href).map((p) => p.href)).toEqual(["https://a.com", "https://b.com/x?y=1"]);
  });
});
