import { describe, expect, it } from "vitest";
import { newChatsGrowth } from "./newChatsGrowth";

describe("newChatsGrowth", () => {
  it("says the 30 day change against the previous 30", () => {
    expect(newChatsGrowth("last_30d", "previous", 140, 154, true)).toEqual({ text: "140 new chats, last 30 days · down 9% on the 30 before", tone: "bad" });
    expect(newChatsGrowth("last_30d", "previous", 140, 100, true)?.tone).toBe("good");
  });
  it("steps aside for other ranges or another comparison", () => {
    expect(newChatsGrowth("last_7d", "previous", 10, 5, true)).toBeNull();
    expect(newChatsGrowth("last_30d", "custom", 10, 5, true)).toBeNull();
    expect(newChatsGrowth("last_30d", "off", 10, 5, false)).toBeNull();
  });
});
