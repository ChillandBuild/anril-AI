import { describe, expect, it } from "vitest";
import { leadBusinessLabel } from "./LeadBusinessChip";
import type { BusinessLine } from "@/lib/businessLinesApi";

const line = (id: string, name: string): BusinessLine => ({ id, name, blurb: "", about: "", position: 0, active: true });
const LINES = [line("a", "Astro"), line("b", "Books")];

describe("leadBusinessLabel", () => {
  it("a lead with no business has not picked one yet (not Shared)", () => {
    expect(leadBusinessLabel(null, LINES)).toBe("Not picked yet");
    expect(leadBusinessLabel(undefined, LINES)).toBe("Not picked yet");
  });

  it("names the lead's business", () => {
    expect(leadBusinessLabel("b", LINES)).toBe("Books");
  });

  it("an archived business counts as not picked, as it does for the AI", () => {
    expect(leadBusinessLabel("gone", LINES)).toBe("Not picked yet");
  });
});
