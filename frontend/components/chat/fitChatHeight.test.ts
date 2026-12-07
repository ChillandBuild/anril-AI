import { describe, expect, it } from "vitest";
import { fitChatHeight } from "./fitChatHeight";

const base = { viewportHeight: 800, transcriptTop: 260, belowHeight: 100, reserve: 24, min: 224 };

describe("fitChatHeight", () => {
  it("fills what is left of the screen after the stuff above and below the chat", () => {
    // 800 - 260 - 100 - 24 = 416
    expect(fitChatHeight(base)).toBe(416);
  });

  it("gets taller when the yellow row above is gone", () => {
    expect(fitChatHeight({ ...base, transcriptTop: 190 })).toBe(486);
  });

  it("never goes below the minimum on a short screen, so the page scrolls instead", () => {
    expect(fitChatHeight({ ...base, viewportHeight: 500 })).toBe(224);
  });

  it("rounds to a whole pixel", () => {
    expect(fitChatHeight({ ...base, transcriptTop: 260.6 })).toBe(415);
  });
});
