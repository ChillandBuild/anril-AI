import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { MoneyLine } from "./MoneyLine";

describe("MoneyLine", () => {
  it("shows both numbers and links to Orders", () => {
    const html = renderToStaticMarkup(<MoneyLine numbers={{ money_in_paise: 12400000, to_collect_paise: 320000 }} />);
    expect(html).toContain("₹1,24,000 in today · ₹3,200 still to collect");
    expect(html).toContain('href="/dashboard/deals"');
    expect(html).toContain("Orders");
  });

  it("draws nothing for a person who cannot see money", () => {
    expect(renderToStaticMarkup(<MoneyLine numbers={null} />)).toBe("");
  });
});
