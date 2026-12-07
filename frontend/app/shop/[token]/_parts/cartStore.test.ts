import { describe, expect, it, vi } from "vitest";
import { ShopApiError, type CartLine, type CartView } from "@/lib/shopApi";
import {
  cartCount, clearPending, findLine, makeLineSetter, parsePending, pendingDone, placeFailureAction, readPending, savePending, withLine,
} from "./cartStore";

function line(item_id: string, qty: number, variant_id: string | null = null): CartLine {
  return { item_id, variant_id, name: `Item ${item_id}`, photo_url: null, label: "", unit_price_paise: 50000, qty, short: false };
}

function view(lines: CartLine[], items_paise = 0): CartView {
  return { lines, items_paise, delivery_paise: 0, cod_paise: 0, total_paise: items_paise, cod_allowed: false, charge_gst_rate: 0 };
}

function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

/** A fake SWR cache: read/write one value, every write recorded. */
function store(initial: CartView) {
  let current = initial;
  const writes: CartView[] = [];
  return {
    read: () => current,
    write: (v: CartView) => { current = v; writes.push(v); },
    writes,
    get current() { return current; },
  };
}

describe("setLine", () => {
  it("shows the new quantity at once, then the server's value wins", async () => {
    const s = store(view([line("a", 1)], 50000));
    const server = deferred<CartView>();
    const put = vi.fn().mockReturnValue(server.promise);
    const setLine = makeLineSetter({ read: s.read, write: s.write, put });

    const done = setLine("a", null, 3);
    expect(s.current.lines[0].qty).toBe(3); // optimistic, before the server answers
    expect(put).toHaveBeenCalledWith("a", null, 3);

    server.resolve(view([line("a", 2)], 100000)); // the server capped it at the 2 left
    await done;
    expect(s.current.lines[0].qty).toBe(2);
    expect(s.current.items_paise).toBe(100000);
  });

  it("qty 0 removes the line", async () => {
    const s = store(view([line("a", 1), line("b", 2, "v1")]));
    const server = deferred<CartView>();
    const setLine = makeLineSetter({ read: s.read, write: s.write, put: () => server.promise });

    const done = setLine("b", "v1", 0);
    expect(s.current.lines.map((l) => l.item_id)).toEqual(["a"]);
    server.resolve(view([line("a", 1)]));
    await done;
    expect(s.current.lines).toHaveLength(1);
  });

  it("an older answer arriving last does not undo a newer tap", async () => {
    const s = store(view([line("a", 1)]));
    const first = deferred<CartView>();
    const second = deferred<CartView>();
    const put = vi.fn().mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    const setLine = makeLineSetter({ read: s.read, write: s.write, put });

    const p1 = setLine("a", null, 2);
    const p2 = setLine("a", null, 3);
    second.resolve(view([line("a", 3)]));
    await p2;
    first.resolve(view([line("a", 2)]));
    await p1;
    expect(s.current.lines[0].qty).toBe(3);
  });

  it("a refused change goes back to what the cart was and rethrows", async () => {
    const s = store(view([line("a", 1)]));
    const setLine = makeLineSetter({ read: s.read, write: s.write, put: () => Promise.reject(new Error("Sorry, this is sold out.")) });
    await expect(setLine("a", null, 4)).rejects.toThrow("Sorry, this is sold out.");
    expect(s.current.lines[0].qty).toBe(1);
  });

  it("a new line shows at once when its details are given", async () => {
    const s = store(view([]));
    const server = deferred<CartView>();
    const setLine = makeLineSetter({ read: s.read, write: s.write, put: () => server.promise });
    const done = setLine("c", "v9", 1, { name: "Kurti", photo_url: null, label: "L", unit_price_paise: 99900 });
    expect(s.current.lines).toEqual([expect.objectContaining({ item_id: "c", variant_id: "v9", qty: 1, name: "Kurti" })]);
    server.resolve(view([line("c", 1, "v9")]));
    await done;
  });

  it("a new line without details waits for the server", async () => {
    const s = store(view([]));
    const server = deferred<CartView>();
    const setLine = makeLineSetter({ read: s.read, write: s.write, put: () => server.promise });
    const done = setLine("c", null, 1);
    expect(s.current.lines).toEqual([]);
    server.resolve(view([line("c", 1)]));
    await done;
    expect(s.current.lines).toHaveLength(1);
  });
});

describe("helpers", () => {
  it("withLine matches item and size together", () => {
    const v = view([line("a", 1, "v1"), line("a", 1, "v2")]);
    expect(withLine(v, "a", "v2", 5).lines.map((l) => l.qty)).toEqual([1, 5]);
  });
  it("findLine and cartCount", () => {
    const v = view([line("a", 2), line("b", 3, "v1")]);
    expect(findLine(v, "b", "v1")?.qty).toBe(3);
    expect(findLine(v, "b", null)).toBeUndefined();
    expect(cartCount(v)).toBe(5);
    expect(cartCount(undefined)).toBe(0);
  });
});

describe("placeFailureAction (what to do when placing an order fails)", () => {
  it("a lost answer resends the same order key: the order may already exist and the cart is already empty", () => {
    expect(placeFailureAction(new ShopApiError({ kind: "network", message: "x" }))).toBe("retry");
    expect(placeFailureAction(new TypeError("Failed to fetch"))).toBe("retry");
  });
  it("an order still being made is retried with the same key too", () => {
    const busy = "Your order is still being placed. Please wait a moment and try again.";
    expect(placeFailureAction(new ShopApiError({ kind: "conflict", message: busy }))).toBe("retry");
  });
  it("a refusal the customer can act on is shown", () => {
    expect(placeFailureAction(new ShopApiError({ kind: "conflict", message: "Only 2 left of Kurti. Change the quantity to continue." }))).toBe("show");
    expect(placeFailureAction(new ShopApiError({ kind: "invalid", message: "x" }))).toBe("show");
  });
  it("an expired link or closed shop is gone", () => {
    expect(placeFailureAction(new ShopApiError({ kind: "expired" }))).toBe("gone");
    expect(placeFailureAction(new ShopApiError({ kind: "closed" }))).toBe("gone");
  });
});

describe("an online order waiting for payment (kept in sessionStorage)", () => {
  const now = Date.UTC(2026, 11, 3, 12);
  const order = { bill_token: "b1", pay_url: "https://rzp.io/l/x", total_paise: 109900, at: now - 60_000 };

  it("reads back a recent order", () => {
    expect(parsePending(JSON.stringify(order), now)).toEqual(order);
  });
  it("forgets one older than 24 hours (its pay link has expired)", () => {
    expect(parsePending(JSON.stringify({ ...order, at: now - 24 * 3600_000 - 1 }), now)).toBeNull();
  });
  it("ignores missing, broken or odd-shaped values", () => {
    expect(parsePending(null, now)).toBeNull();
    expect(parsePending("{not json", now)).toBeNull();
    expect(parsePending(JSON.stringify({ ...order, pay_url: 5 }), now)).toBeNull();
    expect(parsePending(JSON.stringify({ ...order, pay_url: "javascript:alert(1)" }), now)).toBeNull();
  });
  it("is cleared once the order is paid or cancelled", () => {
    expect(pendingDone("paid")).toBe(true);
    expect(pendingDone("cancelled")).toBe(true);
    expect(pendingDone("waiting")).toBe(false);
  });
  it("saves, reads and clears per shop link, and never throws when storage is blocked", () => {
    const mem = new Map<string, string>();
    vi.stubGlobal("sessionStorage", {
      getItem: (k: string) => mem.get(k) ?? null, setItem: (k: string, v: string) => { mem.set(k, v); },
      removeItem: (k: string) => { mem.delete(k); },
    });
    savePending("tok", { ...order, at: Date.now() });
    expect(readPending("tok")?.bill_token).toBe("b1");
    expect(readPending("other")).toBeNull();
    clearPending("tok");
    expect(readPending("tok")).toBeNull();
    vi.stubGlobal("sessionStorage", {
      getItem: () => { throw new Error("blocked"); }, setItem: () => { throw new Error("blocked"); },
      removeItem: () => { throw new Error("blocked"); },
    });
    expect(() => savePending("tok", order)).not.toThrow();
    expect(readPending("tok")).toBeNull();
    expect(() => clearPending("tok")).not.toThrow();
    vi.unstubAllGlobals();
  });
});
