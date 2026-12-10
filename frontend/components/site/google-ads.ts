// Google Ads tracking for the public site (account Anril 739-139-5019). One conversion,
// "Lead form - Free website check", counts both a demo-form send and a tap on a wa.me link.
// A visit from a Google ad (gclid in the link) gets "(G)" in its WhatsApp text, so chats
// from Google can be told apart from Meta ones in Anril.

export const ADS_ID = "AW-18621774586";
export const LEAD_SEND_TO = "AW-18621774586/7aq2CPi5zMcdEPr1xq9F";
export const GOOGLE_WA_TEXT = "Hi, free website check (G)";
const GCLID_KEY = "anril_gclid";

type Store = Pick<Storage, "getItem" | "setItem">;

/** This tab's sessionStorage, or null where the browser blocks it: in some browsers even reading
 *  window.sessionStorage throws when site data is blocked. */
export function sessionStore(): Store | null {
  try {
    return window.sessionStorage;
  } catch {
    return null;
  }
}

/** Saves gclid from the URL query; true when this tab came from a Google ad, now or on an earlier page. */
export function rememberGclid(search: string, store: Store | null): boolean {
  const gclid = new URLSearchParams(search).get("gclid");
  if (!store) return Boolean(gclid);
  try {
    if (gclid) store.setItem(GCLID_KEY, gclid);
    return Boolean(gclid || store.getItem(GCLID_KEY));
  } catch {
    // Storage can still refuse a write (quota, private mode): fall back to this page's URL alone.
    return Boolean(gclid);
  }
}

/** The same wa.me link with its typed-in text set to GOOGLE_WA_TEXT; any other link unchanged. */
export function withGoogleText(href: string): string {
  let url: URL;
  try {
    url = new URL(href);
  } catch {
    return href;
  }
  if (url.hostname !== "wa.me") return href;
  // Built by hand: URLSearchParams writes spaces as "+", and the site's own wa.me links use %20.
  return `${url.origin}${url.pathname}?text=${encodeURIComponent(GOOGLE_WA_TEXT)}`;
}

type Gtag = (...args: unknown[]) => void;

/** Fires the lead conversion. A no-op when gtag hasn't loaded (ad blockers, slow network). */
export function trackLead(opts: { beacon?: boolean } = {}): void {
  const gtag = typeof window === "undefined" ? undefined : (window as unknown as { gtag?: Gtag }).gtag;
  if (typeof gtag !== "function") return;
  gtag("event", "conversion", {
    send_to: LEAD_SEND_TO,
    value: 1,
    currency: "INR",
    ...(opts.beacon ? { transport_type: "beacon" } : {}),
  });
}
