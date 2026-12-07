import { describe, expect, it } from "vitest";
import { businessLineLabel, businessLineOptions } from "./BusinessLineSelect";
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

  it("never calls an archived or unknown business Shared: the AI hides that row from everyone", () => {
    expect(businessLineLabel("c", LINES)).toBe("Archived business (hidden)");
    expect(businessLineLabel("zzz", LINES)).toBe("Archived business (hidden)");
  });
});

describe("businessLineOptions", () => {
  const ACTIVE = LINES.filter((l) => l.active);

  it("lists Shared then the active businesses, keeping the value", () => {
    expect(businessLineOptions("a", ACTIVE)).toEqual({
      value: "a",
      options: [
        { value: "", label: "Shared (all businesses)" },
        { value: "a", label: "Astro" },
        { value: "b", label: "Books" },
      ],
    });
    expect(businessLineOptions(null, ACTIVE).value).toBe("");
  });

  it("shows an archived current value as its own option instead of silently picking Shared", () => {
    const { value, options } = businessLineOptions("c", ACTIVE);
    expect(value).toBe("c");
    expect(options).toContainEqual({ value: "c", label: "Archived business (hidden)" });
    expect(options).toHaveLength(4);
  });
});
