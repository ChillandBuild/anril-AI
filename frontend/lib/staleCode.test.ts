import { describe, expect, it, vi } from "vitest";
import { isStaleCodeError, reloadOnceForUpdate, RELOADED_KEY } from "./staleCode";

describe("isStaleCodeError", () => {
  it("spots a page that still runs the code from before an update", () => {
    const chunk = Object.assign(new Error("Loading chunk 8123 failed."), { name: "ChunkLoadError" });
    expect(isStaleCodeError(chunk)).toBe(true);
    expect(isStaleCodeError(new Error("Loading CSS chunk 77 failed."))).toBe(true);
    expect(isStaleCodeError(new TypeError("Failed to fetch dynamically imported module: /_next/x.js"))).toBe(true);
    expect(isStaleCodeError(new TypeError("Importing a module script failed."))).toBe(true);
  });

  it("leaves every other error alone", () => {
    expect(isStaleCodeError(new TypeError("Cannot read properties of undefined (reading 'map')"))).toBe(false);
    expect(isStaleCodeError(new Error("Failed to fetch"))).toBe(false);
    expect(isStaleCodeError(null)).toBe(false);
  });
});

describe("reloadOnceForUpdate", () => {
  const storage = () => {
    const m = new Map<string, string>();
    return { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v) };
  };

  it("reloads once, then not again within a minute (no reload loop)", () => {
    const s = storage();
    const reload = vi.fn();
    expect(reloadOnceForUpdate(s, reload, 1_000_000)).toBe(true);
    expect(s.getItem(RELOADED_KEY)).toBe("1000000");
    expect(reloadOnceForUpdate(s, reload, 1_030_000)).toBe(false);
    expect(reload).toHaveBeenCalledTimes(1);
    expect(reloadOnceForUpdate(s, reload, 1_070_000)).toBe(true);
    expect(reload).toHaveBeenCalledTimes(2);
  });

  it("does nothing when storage is blocked", () => {
    const reload = vi.fn();
    const blocked = { getItem: () => { throw new Error("blocked"); }, setItem: () => { throw new Error("blocked"); } };
    expect(reloadOnceForUpdate(blocked, reload, 1)).toBe(false);
    expect(reload).not.toHaveBeenCalled();
  });
});
