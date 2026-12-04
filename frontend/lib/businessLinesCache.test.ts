import { beforeEach, describe, expect, it } from "vitest";
import { CACHE_MAX_AGE_MS, cachedRead, resetBusinessLines, storeRead } from "./businessLinesCache";

describe("business lines cache", () => {
  beforeEach(() => resetBusinessLines());

  it("is empty at first", () => {
    expect(cachedRead(1000)).toBeNull();
  });

  it("serves the stored read while it is fresh", () => {
    const p = Promise.resolve(1);
    storeRead(p, 1000);
    expect(cachedRead(1000 + CACHE_MAX_AGE_MS)).toBe(p);
  });

  it("drops a read older than the max age", () => {
    storeRead(Promise.resolve(1), 1000);
    expect(cachedRead(1000 + CACHE_MAX_AGE_MS + 1)).toBeNull();
  });

  it("is emptied by a reset", () => {
    storeRead(Promise.resolve(1), 1000);
    resetBusinessLines();
    expect(cachedRead(1001)).toBeNull();
  });
});
