import { describe, expect, it } from "vitest";
import { growthLabel } from "./growthLabel";

describe("growthLabel", () => {
  it("says the period, what is counted and the change", () => {
    expect(growthLabel(37, 16, "7d")).toBe("37 new leads this week · up 16% on last week");
    expect(growthLabel(140, -9, "30d")).toBe("140 new chats, last 30 days · down 9% on the 30 before");
  });
  it("drops the change when there is none to show", () => {
    expect(growthLabel(37, null, "7d")).toBe("37 new leads this week");
    expect(growthLabel(37, 0, "7d")).toBe("37 new leads this week");
  });
  it("uses the singular for one", () => {
    expect(growthLabel(1, null, "7d")).toBe("1 new lead this week");
    expect(growthLabel(1, null, "30d")).toBe("1 new chat, last 30 days");
  });
});
