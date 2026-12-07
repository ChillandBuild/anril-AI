import { describe, expect, it } from "vitest";
import { closedChatActions, feedbackVisible } from "./chatWindow";

describe("closedChatActions", () => {
  it("closed window: banner link only, no quick button", () => {
    expect(closedChatActions({ replyLocked: true })).toEqual({
      bannerLink: true,
      quickButton: false,
      barText: "Reply window closed",
    });
  });

  it("open window: quick template button stays, no banner link", () => {
    expect(closedChatActions({ replyLocked: false })).toEqual({
      bannerLink: false,
      quickButton: true,
      barText: "",
    });
  });
});

describe("feedbackVisible", () => {
  const base = { isPhone: false, hovered: false, focused: false, selected: false, given: false };
  it("laptop: hidden until the pointer is on the message", () => {
    expect(feedbackVisible(base)).toBe(false);
    expect(feedbackVisible({ ...base, hovered: true })).toBe(true);
  });
  it("laptop: keyboard focus reveals it", () => {
    expect(feedbackVisible({ ...base, focused: true })).toBe(true);
  });
  it("laptop: a tap-selection alone does not matter", () => {
    expect(feedbackVisible({ ...base, selected: true })).toBe(false);
  });
  it("phone: shows only on the tapped message", () => {
    const phone = { ...base, isPhone: true };
    expect(feedbackVisible(phone)).toBe(false);
    expect(feedbackVisible({ ...phone, selected: true })).toBe(true);
    expect(feedbackVisible({ ...phone, hovered: true })).toBe(false);
    expect(feedbackVisible({ ...phone, focused: true })).toBe(true);
  });
  it("feedback already given stays visible everywhere", () => {
    expect(feedbackVisible({ ...base, given: true })).toBe(true);
    expect(feedbackVisible({ ...base, isPhone: true, given: true })).toBe(true);
  });
});
