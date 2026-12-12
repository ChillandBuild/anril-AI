import { describe, expect, it } from "vitest";
import { ALTERNATIVE_PAGES } from "./alternative-pages";
import { findPost, type Post } from "./blog-posts";

const post = (slug: string): Post => findPost(slug)!;
const headings = (p: Post) => p.body.flatMap((b) => (b.type === "h2" ? [b.text] : []));

describe("alternative pages", () => {
  it.each(ALTERNATIVE_PAGES.map((p) => [p.slug, p] as const))("%s compares only its own tool with Anril, at the 5 December prices", (_, page) => {
    const tool = page.label.replace(" alternative", "");
    const section = page.sections.find((s) => s.table);
    expect(section?.h).toBe(`${tool} and Anril side by side`);
    expect(section?.table?.head).toEqual(["", tool, "Anril"]);
    expect(section?.table?.rows.every((r) => r.length === 3)).toBe(true);
    expect(section?.link?.href).toBe("/blog/wati-vs-interakt-vs-aisensy-vs-anril");
    const text = JSON.stringify(page);
    expect(text).not.toMatch(/13 Nov/);
    expect(text).toContain("5 December 2026");
    expect(page.title).toBe(`${tool} Alternative in India (2026): Price and Features Compared | Anril AI`);
  });

  it("starts from the same Anril price and the comparison article's vendor prices", () => {
    const table = findPost("wati-vs-interakt-vs-aisensy-vs-anril")!.body.find((b) => b.type === "table");
    const article = JSON.stringify(table);
    for (const page of ALTERNATIVE_PAGES) {
      for (const price of JSON.stringify(page.sections.find((s) => s.table)?.table).match(/₹[\d,]+\d/g) ?? []) expect(article).toContain(price);
    }
  });
});

describe("article updates", () => {
  it("Instagram: quick answer, new sections and questions", () => {
    const p = post("instagram-auto-dm-reply-automatically");
    expect(p.quickAnswer).toMatch(/^To auto reply on Instagram for free/);
    const h = headings(p);
    expect(h.indexOf("Free Instagram auto reply tools from Meta")).toBe(h.indexOf("Three kinds of Instagram auto-reply") + 1);
    expect(h).toEqual(expect.arrayContaining(["Instagram auto reply message examples", "Free tools or an AI agent: which one do you need?"]));
    expect(p.faqs).toHaveLength(8);
  });

  it("Pricing: campaign costs follow from the rates on the page", () => {
    const p = post("whatsapp-business-api-pricing-india");
    const i = p.body.findIndex((b) => b.type === "h2" && b.text === "What a campaign costs");
    const table = p.body.slice(i).find((b) => b.type === "table");
    if (table?.type !== "table") throw new Error("no campaign table");
    const num = (s: string) => Number(s.replace(/[₹,]/g, ""));
    for (const [sent, marketing, utility] of table.rows) {
      expect(num(marketing)).toBe(Math.round(Number((num(sent) * 0.8631).toFixed(4))));
      expect(num(utility)).toBe(Math.round(Number((num(sent) * 0.115).toFixed(4))));
    }
    expect(p.faqs).toHaveLength(8);
  });

  it("asks no question twice in one article", () => {
    for (const p of [post("instagram-auto-dm-reply-automatically"), post("whatsapp-business-api-pricing-india")]) {
      expect(new Set(p.faqs.map((f) => f.q)).size).toBe(p.faqs.length);
    }
  });
});
