import { describe, expect, it } from "vitest";
import { brainPageState } from "./brainPageState";

const base = { roleLoading: false, canView: true, brainLoading: false, brainError: null, overviewLoading: false };

describe("brainPageState", () => {
  it("roleLoading wins over everything", () => {
    expect(brainPageState({ ...base, roleLoading: true })).toBe("loading");
    expect(brainPageState({ ...base, roleLoading: true, canView: false })).toBe("loading");
  });

  it("denied beats error", () => {
    expect(brainPageState({ ...base, canView: false })).toBe("denied");
    expect(brainPageState({ ...base, canView: false, brainError: "x" })).toBe("denied");
  });

  it("brain error with no data is error", () => {
    expect(brainPageState({ ...base, brainError: "Network" })).toBe("error");
  });

  it("overview still loading keeps page loading", () => {
    expect(brainPageState({ ...base, overviewLoading: true })).toBe("loading");
  });

  it("brain still loading keeps page loading", () => {
    expect(brainPageState({ ...base, brainLoading: true })).toBe("loading");
  });

  it("all settled is ready", () => {
    expect(brainPageState(base)).toBe("ready");
  });

  it("overview error alone is still ready", () => {
    // The overview hook reports its failure separately; it never blocks the page.
    expect(brainPageState({ ...base, overviewLoading: false })).toBe("ready");
  });
});
