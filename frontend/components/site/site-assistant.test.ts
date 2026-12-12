import { describe, expect, it, vi } from "vitest";
import { PASS_KEY, forgetPass, getPass, type VisitorPass } from "./site-assistant";

const NOW = 1_800_000_000_000;
const pass = (exp: number): VisitorPass => ({ companion_id: "c1", user_id: "anril-site-visitor:a", exp, signature: "s" });

function memory(initial?: string) {
  const data = new Map(initial === undefined ? [] : [[PASS_KEY, initial]]);
  return { getItem: (k: string) => data.get(k) ?? null, setItem: (k: string, v: string) => void data.set(k, v), removeItem: (k: string) => void data.delete(k), data };
}

describe("getPass", () => {
  it("reuses a saved pass, so the visitor keeps their chat on the next page", async () => {
    const saved = pass(NOW / 1000 + 3600);
    const fetchPass = vi.fn();
    expect(await getPass(memory(JSON.stringify(saved)), fetchPass, NOW)).toEqual(saved);
    expect(fetchPass).not.toHaveBeenCalled();
  });

  it.each([["none saved", undefined], ["about to expire", JSON.stringify(pass(NOW / 1000 + 60))], ["broken", "{oops"], ["wrong shape", "{}"]])(
    "asks for a new pass when %s",
    async (_, saved) => {
      const fresh = pass(NOW / 1000 + 86400);
      const store = memory(saved);
      expect(await getPass(store, async () => fresh, NOW)).toEqual(fresh);
      expect(JSON.parse(store.data.get(PASS_KEY)!)).toEqual(fresh);
    },
  );

  it("asks for a new pass after the saved one was refused", async () => {
    const fresh = { ...pass(NOW / 1000 + 86400), user_id: "anril-site-visitor:b" };
    const store = memory(JSON.stringify(pass(NOW / 1000 + 3600)));
    forgetPass(store);
    expect(await getPass(store, async () => fresh, NOW)).toEqual(fresh);
  });

  it("still opens the chat when the browser blocks storage", async () => {
    const fresh = pass(NOW / 1000 + 86400);
    const blocked = { getItem: () => { throw new Error("blocked"); }, setItem: () => { throw new Error("blocked"); }, removeItem: () => { throw new Error("blocked"); } };
    expect(await getPass(blocked, async () => fresh, NOW)).toEqual(fresh);
    expect(() => forgetPass(blocked)).not.toThrow();
    expect(await getPass(null, async () => fresh, NOW)).toEqual(fresh);
  });
});
