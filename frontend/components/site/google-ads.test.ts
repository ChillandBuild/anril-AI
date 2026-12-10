import { afterEach, describe, expect, it, vi } from "vitest";
import { GOOGLE_WA_TEXT, LEAD_SEND_TO, rememberGclid, sessionStore, trackLead, withGoogleText } from "./google-ads";

function memoryStore(initial: Record<string, string> = {}) {
  const data = { ...initial };
  return {
    data,
    getItem: (k: string) => (k in data ? data[k] : null),
    setItem: (k: string, v: string) => {
      data[k] = v;
    },
  };
}

describe("rememberGclid", () => {
  it("saves a gclid from the URL", () => {
    const store = memoryStore();
    expect(rememberGclid("?gclid=abc&x=1", store)).toBe(true);
    expect(Object.values(store.data)).toContain("abc");
  });

  it("remembers it on a later page", () => {
    const store = memoryStore();
    rememberGclid("?gclid=abc", store);
    expect(rememberGclid("", store)).toBe(true);
  });

  it("is false for a normal visit", () => {
    expect(rememberGclid("?utm_source=meta", memoryStore())).toBe(false);
  });

  it("works with no storage (blocked by the browser)", () => {
    expect(rememberGclid("?gclid=abc", null)).toBe(true);
    expect(rememberGclid("", null)).toBe(false);
  });
});

describe("sessionStore", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("is null when reading sessionStorage throws", () => {
    vi.stubGlobal("window", {
      get sessionStorage(): Storage {
        throw new Error("SecurityError");
      },
    });
    expect(sessionStore()).toBeNull();
  });
});

describe("withGoogleText", () => {
  const text = (href: string) => new URL(href).searchParams.get("text");

  it("replaces existing text", () => {
    expect(text(withGoogleText("https://wa.me/919047370380?text=Hi%2C%20free%20AI%20audit"))).toBe(GOOGLE_WA_TEXT);
  });

  it("adds text when there is none", () => {
    const out = withGoogleText("https://wa.me/919047370380");
    expect(out.startsWith("https://wa.me/919047370380")).toBe(true);
    expect(text(out)).toBe(GOOGLE_WA_TEXT);
  });

  it("encodes spaces as %20, not +, like the site's own WhatsApp links", () => {
    const out = withGoogleText("https://wa.me/919047370380?text=Hi");
    expect(out).toBe("https://wa.me/919047370380?text=Hi%2C%20free%20website%20check%20(G)");
  });

  it("leaves other links alone", () => {
    expect(withGoogleText("https://example.com/?text=x")).toBe("https://example.com/?text=x");
    expect(withGoogleText("https://wa.me.evil.com/1?text=x")).toBe("https://wa.me.evil.com/1?text=x");
  });
});

describe("trackLead", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("calls gtag with the lead send_to", () => {
    const gtag = vi.fn();
    vi.stubGlobal("window", { gtag });
    trackLead();
    expect(gtag).toHaveBeenCalledWith("event", "conversion", { send_to: LEAD_SEND_TO, value: 1, currency: "INR" });
  });

  it("with beacon adds transport_type", () => {
    const gtag = vi.fn();
    vi.stubGlobal("window", { gtag });
    trackLead({ beacon: true });
    expect(gtag.mock.calls[0][2]).toMatchObject({ transport_type: "beacon" });
  });

  it("is a no-op without gtag", () => {
    vi.stubGlobal("window", {});
    expect(() => trackLead()).not.toThrow();
  });
});
