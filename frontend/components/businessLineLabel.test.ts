import { describe, expect, it } from "vitest";
import { businessLineLabel } from "./BusinessLineSelect";
import type { BusinessLine } from "@/lib/businessLinesApi";

const line = (id: string, name: string, active = true): BusinessLine => ({
  id, name, blurb: "", about: "", position: 0, active,
});
const LINES = [line("a", "Astro"), line("b", "Books"), line("c", "Old shop", false)];

describe("businessLineLabel", () => {
  it("reads Shared for no business", () => {
    expect(businessLineLabel(null, LINES)).toBe("Shared");
    expect(businessLineLabel(undefined, LINES)).toBe("Shared");
  });

  it("reads the name of a known business", () => {
    expect(businessLineLabel("a", LINES)).toBe("Astro");
    expect(businessLineLabel("b", LINES)).toBe("Books");
  });

  it("reads Shared for an archived or unknown business", () => {
    expect(businessLineLabel("c", LINES)).toBe("Shared");
    expect(businessLineLabel("zzz", LINES)).toBe("Shared");
  });
});
