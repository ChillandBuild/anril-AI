import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/app/dashboard/home/useHomeData", () => ({ useBusinessDetailsStatus: vi.fn() }));

import { FinishBusinessDetailsView } from "./FinishBusinessDetailsCard";

describe("FinishBusinessDetailsView", () => {
  it("shows the count and links to business details when something is missing", () => {
    const html = renderToStaticMarkup(
      <FinishBusinessDetailsView status={{ finished: false, done: 3, total: 4, missing: ["gstin"] }} />,
    );
    expect(html).toContain("Finish your business details (3 of 4 done)");
    expect(html).toContain("Your bills show your name, address and GSTIN. Add the missing ones.");
    expect(html).toContain('href="/dashboard/settings/account"');
  });

  it("is hidden when finished, while loading, or after an error", () => {
    expect(renderToStaticMarkup(<FinishBusinessDetailsView status={{ finished: true, done: 4, total: 4, missing: [] }} />)).toBe("");
    expect(renderToStaticMarkup(<FinishBusinessDetailsView status={undefined} />)).toBe("");
  });
});
