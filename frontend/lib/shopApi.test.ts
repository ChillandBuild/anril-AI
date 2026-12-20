import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  ShopApiError, chargeRows, endsWords, getCart, getOrder, getProduct, getQuote, newClientRef, placeOrder, putCartLine, rupees,
  savedCode, saveCode, type Quote,
} from "./shopApi";

function answer(status: number, body: unknown) {
  return vi.fn().mockResolvedValue(new Response(JSON.stringify(body), {
    status, headers: { "Content-Type": "application/json" },
  }));
}

async function failureOf(p: Promise<unknown>) {
  try {
    await p;
  } catch (e) {
    expect(e).toBeInstanceOf(ShopApiError);
    return (e as ShopApiError).failure;
  }
  throw new Error("expected the call to fail");
}

afterEach(() => vi.unstubAllGlobals());

describe("errors the customer sees", () => {
  it("an expired link (404) is {kind: expired}", async () => {
    vi.stubGlobal("fetch", answer(404, { detail: "This link has expired" }));
    expect(await failureOf(getCart("tok"))).toEqual({ kind: "expired" });
  });

  it("a closed shop (410) is {kind: closed}", async () => {
    vi.stubGlobal("fetch", answer(410, { detail: "The shop is closed right now" }));
    expect(await failureOf(getCart("tok"))).toEqual({ kind: "closed" });
  });

  it("a short-stock 409 passes the server's sentence through as-is", async () => {
    const msg = "Only 2 left of Red kurti (L). Change the quantity to continue.";
    vi.stubGlobal("fetch", answer(409, { detail: msg }));
    expect(await failureOf(putCartLine("tok", "item-1", "v-1", 5))).toEqual({ kind: "conflict", message: msg });
  });

  it("a product taken off the shop (404, link still good) is missing, not expired", async () => {
    vi.stubGlobal("fetch", answer(404, { detail: "Not found" }));
    expect((await failureOf(getProduct("tok", "item-1"))).kind).toBe("missing");
  });

  it("no internet is {kind: network}", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    expect((await failureOf(getOrder("tok", "bill"))).kind).toBe("network");
  });

  it("a 422 shows a plain retry sentence, never the validation dump", async () => {
    vi.stubGlobal("fetch", answer(422, { detail: [{ loc: ["body", "client_ref"], msg: "bad" }] }));
    expect(await failureOf(placeOrder("tok", {
      client_ref: "abcdefgh", payment: "online", address: { saved_id: "a1" },
    }))).toEqual({ kind: "invalid", message: "Something went wrong. Please try again." });
  });
});

describe("requests", () => {
  it("sets a cart line with PUT and the token in the path", async () => {
    const view = { lines: [], items_paise: 0, delivery_paise: 0, cod_paise: 0, total_paise: 0, cod_allowed: false, charge_gst_rate: 0 };
    const fetchMock = answer(200, view);
    vi.stubGlobal("fetch", fetchMock);
    expect(await putCartLine("a/b", "item-1", null, 0)).toEqual(view);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toMatch(/\/api\/v1\/public\/shop\/a%2Fb\/cart\/lines$/);
    expect(init.method).toBe("PUT");
    expect(JSON.parse(init.body)).toEqual({ item_id: "item-1", variant_id: null, qty: 0 });
  });
  it("a quote sends the code only when there is one", async () => {
    const fetchMock = vi.fn().mockImplementation(async () => new Response("{}", { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    await getQuote("tok", "online", "DIWALI10");
    await getQuote("tok", "cod");
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ payment: "online", code: "DIWALI10" });
    expect(JSON.parse(fetchMock.mock.calls[1][1].body)).toEqual({ payment: "cod" });
  });
});

describe("rupees", () => {
  it("shows whole rupees when exact, paise otherwise (same as the bill)", () => {
    expect(rupees(109900)).toBe("₹1,099");
    expect(rupees(4000)).toBe("₹40");
    expect(rupees(119950)).toBe("₹1,199.50");
    expect(rupees(0)).toBe("₹0");
  });
});

describe("newClientRef", () => {
  it("fits the server's 8-64 chars of [A-Za-z0-9_-] and differs each time", () => {
    const a = newClientRef();
    expect(a).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(newClientRef()).not.toBe(a);
  });
});

describe("chargeRows", () => {
  const base: Quote = {
    lines: [], items_paise: 200000, delivery_paise: 0, cod_paise: 0, total_paise: 200000,
    cod_allowed: true, charge_gst_rate: 5, gst_paise: 9524, online_allowed: true,
  };
  it("free delivery, GST already inside the prices", () => {
    expect(chargeRows(base)).toEqual({
      rows: [{ label: "Items", value: "₹2,000" }, { label: "Delivery", value: "Free" }],
      total: "₹2,000", gstNote: "Includes GST ₹95.24",
    });
  });
  it("delivery, COD charge and GST added on top, each its own row", () => {
    expect(chargeRows({ ...base, delivery_paise: 6000, cod_paise: 4000, gst_paise: 10500, total_paise: 220500 })).toEqual({
      rows: [
        { label: "Items", value: "₹2,000" }, { label: "Delivery", value: "₹60" },
        { label: "Cash on delivery charge", value: "₹40" }, { label: "GST", value: "₹105" },
      ],
      total: "₹2,205", gstNote: null,
    });
  });
  it("no GST line when the shop charges none", () => {
    expect(chargeRows({ ...base, gst_paise: 0 }).gstNote).toBeNull();
  });
  it("a working code is its own row and GST stays inside the prices", () => {
    const q = { ...base, total_paise: 180000, gst_paise: 8571,
      coupon: { code: "DIWALI10", ok: true, discount_paise: 20000, message: "DIWALI10 applied: ₹200 off" } };
    expect(chargeRows(q)).toEqual({
      rows: [{ label: "Items", value: "₹2,000" }, { label: "Delivery", value: "Free" }, { label: "Code DIWALI10", value: "−₹200" }],
      total: "₹1,800", gstNote: "Includes GST ₹85.71",
    });
    expect(chargeRows({ ...q, coupon: { ...q.coupon, ok: false, discount_paise: 0 }, total_paise: 200000 }).rows).toHaveLength(2);
  });
});

describe("offers", () => {
  beforeEach(() => {
    const store = new Map<string, string>();
    vi.stubGlobal("localStorage", {
      getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => store.set(k, v),
      removeItem: (k: string) => store.delete(k),
    });
  });
  it("a sale's end is said as a day", () => {
    expect(endsWords("2026-11-02T18:29:00Z")).toBe("Ends Mon 2 Nov");
    expect(endsWords(null)).toBeNull();
  });
  it("the offer link's code is kept per shop link until it's cleared", () => {
    saveCode("tok", " diwali10 ");
    expect(savedCode("tok")).toBe("DIWALI10");
    expect(savedCode("other")).toBe("");
    saveCode("tok", "");
    expect(savedCode("tok")).toBe("");
  });
});
