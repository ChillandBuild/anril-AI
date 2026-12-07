import { describe, expect, it } from "vitest";
import { prefillSoldBy } from "./prefill";

describe("New bill Handled by prefill", () => {
  it("fills the person who chatted when nobody is picked", () => {
    expect(prefillSoldBy("", "c1", ["c1"])).toBe("c1");
  });
  it("never overwrites staff's own pick", () => {
    expect(prefillSoldBy("c2", "c1", ["c1", "c2"])).toBe("c2");
  });
  it("ignores someone no longer on the team", () => {
    expect(prefillSoldBy("", "gone", ["c1"])).toBe("");
  });
  it("stays empty when nobody handled the chat, and never picks AI", () => {
    expect(prefillSoldBy("", null, ["c1"])).toBe("");
    expect(prefillSoldBy("", "ai", ["c1"])).toBe("");
  });
});
