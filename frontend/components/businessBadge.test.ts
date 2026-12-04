import { describe, expect, it } from "vitest";
import { withBusinessLine } from "./BusinessBadge";

describe("withBusinessLine", () => {
  it("adds the label only when the select is shown", () => {
    expect(withBusinessLine({ title: "x" }, true, "a")).toEqual({ title: "x", business_line_id: "a" });
    expect(withBusinessLine({ title: "x" }, true, null)).toEqual({ title: "x", business_line_id: null });
  });

  it("leaves the body untouched when the select is hidden", () => {
    const body = { title: "x" };
    expect(withBusinessLine(body, false, "a")).toBe(body);
    expect("business_line_id" in withBusinessLine(body, false, null)).toBe(false);
  });
});
