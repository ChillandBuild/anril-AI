import { describe, expect, it } from "vitest";
import { replyChoices } from "./report";

const msg = (over: object) => ({ id: "1", direction: "outbound", text: "We open at 7 am", at: "2026-12-14T00:00:00Z", is_ai: true, ...over });

describe("which reply was wrong", () => {
  it("lists Anril's own replies, newest first", () => {
    expect(replyChoices([
      msg({ id: "old" }), msg({ id: "lead", direction: "inbound", is_ai: false }), msg({ id: "person", is_ai: false }),
      msg({ id: undefined }), msg({ id: "new", text: "  " }),
    ]).map((c) => [c.value, c.text])).toEqual([["new", "(no text)"], ["old", "We open at 7 am"]]);
  });
});
