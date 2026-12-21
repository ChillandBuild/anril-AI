import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { DayDetail } from "@/lib/attendancePublic";
import { DashboardView, type Actions } from "./Dashboard";
import { DashboardStore } from "./dashboardState";
import { endedLink, fakeApi, home, later, link, settle } from "./testing";

let storage: Map<string, string>;
beforeEach(() => {
  storage = new Map();
  vi.stubGlobal("sessionStorage", {
    getItem: (k: string) => storage.get(k) ?? null, setItem: (k: string, v: string) => storage.set(k, v), removeItem: (k: string) => storage.delete(k),
  });
});
afterEach(() => vi.unstubAllGlobals());

const ME = "GET /me?month=&day=";

async function opened(answers: Parameters<typeof fakeApi>[0]) {
  const sent = fakeApi({ "GET /me/open/T": [link()], "POST /me/open/T": [{ session: "S1" }], [ME]: [home()], ...answers });
  const store = new DashboardStore("T");
  store.start();
  await settle();
  const act: Actions = { ...store, load: () => store.load(), open: () => store.open(), show: (m, d) => store.show(m, d), cancel: (w, id) => store.cancel(w, id),
    selfie: (id) => store.selfie(id), close: () => store.close(), apply: () => void store.apply() };
  return { store, sent, html: () => renderToStaticMarkup(<DashboardView state={store.get()} act={act} />) };
}

async function signedIn(answers: Parameters<typeof fakeApi>[0] = {}) {
  const it = await opened(answers);
  await it.store.open();
  return it;
}

describe("the link's button", () => {
  it("opening the page alone does not use the link up", async () => {
    const { sent, html } = await opened({});
    expect(sent).toEqual([{ method: "GET", path: "/me/open/T", body: undefined, session: undefined }]);
    for (const text of ["Hi Asha", "Tap the button.", ">OPEN</button>"]) expect(html()).toContain(text);
  });

  it("the button opens the dashboard, once for a double tap, and keeps the session for this tab", async () => {
    const slow = later();
    const { store, sent, html } = await opened({ "POST /me/open/T": [slow.promise] });
    const taps = [store.open(), store.open()];
    expect(html()).toMatch(/disabled=""[^>]*>OPEN</);
    slow.answer({ session: "S1" });
    await Promise.all(taps);
    expect(sent.filter((s) => s.method === "POST")).toHaveLength(1);
    expect(sent.at(-1)).toMatchObject({ path: "/me?month=&day=", session: "S1" });
    expect(JSON.parse(storage.get("staff-attendance") ?? "")).toEqual({ token: "T", session: "S1" });
    expect(html()).toContain("Asha · December 2026");
  });

  it("refused (used meanwhile, or switched off): the API's ended page", async () => {
    const { store, html } = await opened({ "POST /me/open/T": [{ session: null }], "GET /me/open/ended": [endedLink] });
    await store.open();
    expect(html()).toContain("CLOSED");
    expect(html()).not.toContain("<button");
    expect(storage.size).toBe(0);
  });

  it.each([["ended", endedLink], ["paused", link({ state: "paused", title: "Acme", text: "Paused", hello: "", button: "" })]])(
    "%s link: no button", async (_name, page) => {
      const { html } = await opened({ "GET /me/open/T": [page] });
      expect(html()).toContain(page.text);
      expect(html()).not.toContain("<button");
    });

  it("no internet on the button: says so in their language and the button works again", async () => {
    const { store, html } = await opened({ "GET /me/open/T": [link({ lang: "ta" })], "POST /me/open/T": ["no internet", { session: "S1" }] });
    await store.open();
    expect(html()).toContain("இணைக்க முடியவில்லை.");
    expect(html()).not.toContain("Cannot connect.");
    await store.open();
    expect(html()).toContain("Asha · December 2026");
  });

  it("no answer to the button, and the link is used now: the ended page with its 'new link' words, not a dead button", async () => {
    const { store, sent, html } = await opened({ "GET /me/open/T": [link(), endedLink], "POST /me/open/T": ["no internet"] });
    await store.open();
    expect(sent.at(-1)).toMatchObject({ method: "GET", path: "/me/open/T" });
    expect(html()).toContain("ASK AGAIN");
    expect(html()).not.toContain("<button");
    expect(html()).not.toContain("Cannot connect.");
  });

  it("no answer to the button and none to the page either: says it cannot connect, the button stays", async () => {
    const { store, html } = await opened({ "GET /me/open/T": [link(), "no internet"], "POST /me/open/T": ["no internet"] });
    await store.open();
    expect(html()).toContain("Cannot connect.");
    expect(html()).toContain(">OPEN</button>");
  });
});

describe("a used link in the same tab", () => {
  it("still opens while its session lives, without asking for the link again", async () => {
    storage.set("staff-attendance", JSON.stringify({ token: "T", session: "S0" }));
    const { sent, html } = await opened({});
    expect(sent).toEqual([{ method: "GET", path: "/me?month=&day=", body: undefined, session: "S0" }]);
    expect(html()).toContain("Hi Asha");
  });

  it("a session of another link is not used", async () => {
    storage.set("staff-attendance", JSON.stringify({ token: "OTHER", session: "S0" }));
    const { sent } = await opened({});
    expect(sent.map((s) => s.path)).toEqual(["/me/open/T"]);
  });

  it("401: the session is forgotten and the link's own page says it ended", async () => {
    storage.set("staff-attendance", JSON.stringify({ token: "T", session: "S0" }));
    const { html } = await opened({ [ME]: [[401, { detail: "ended" }]], "GET /me/open/T": [endedLink] });
    expect(html()).toContain("ASK AGAIN");
    expect(storage.size).toBe(0);
  });
});

describe("the dashboard", () => {
  it("shows calendar, balance, leave with cancel, requests, apply and close", async () => {
    const { html } = await signedIn();
    for (const text of ["Hi Asha", "Acme · only you", "[cal.prev]", "Late by 12 min", "Casual", ">–<", "24 Dec", "Waiting", "[dash.cancel]",
      "Permission", "bank", "Approved", "[dash.apply]", "[dash.applyP]", "[dash.logout]", "[day.pick]", 'href="#leave"']) {
      expect(html()).toContain(text);
    }
    expect(html()).not.toContain("[cal.next]");
    expect(html()).not.toContain('id="salary"');
    expect(html().match(/\[dash\.cancel\]/g)).toHaveLength(1);
  });

  it("the salary box and its menu entry only when the API sends a salary; apply only when leave is on", async () => {
    const { html } = await signedIn({ [ME]: [home({ salary: "December so far: ₹12,000", can_apply: false })] });
    expect(html()).toContain("December so far: ₹12,000");
    expect(html()).toContain('href="#salary"');
    expect(html()).not.toContain("[dash.apply]");
  });

  it("the previous month and a picked day are asked with the same session", async () => {
    const { store, sent } = await signedIn({ "GET /me?month=2026-11&day=": [home()], "GET /me?month=&day=2026-12-02": [home()] });
    await store.show("2026-11", "");
    await store.show("", "2026-12-02");
    expect(sent.slice(-2).map((s) => [s.path, s.session])).toEqual([["/me?month=2026-11&day=", "S1"], ["/me?month=&day=2026-12-02", "S1"]]);
  });

  it("quick taps on days: the last one is shown", async () => {
    const slow = later();
    const { store } = await signedIn({ "GET /me?month=&day=2026-12-01": [slow.promise], "GET /me?month=&day=2026-12-02": [home({ day: "2026-12-02" })] });
    const first = store.show("", "2026-12-01");
    await store.show("", "2026-12-02");
    slow.answer(home({ day: "2026-12-01" }));
    await first;
    expect(store.get().home?.day).toBe("2026-12-02");
  });

  it("cancel: once for a double tap, then the API's answer over the same month", async () => {
    const { store, sent, html } = await signedIn({ "POST /me/leave/7/cancel": [{ message: "Cancelled: Casual, 24 Dec" }], "GET /me?month=2026-12&day=": [home({ leaves: [] })] });
    await Promise.all([store.cancel("leave", 7), store.cancel("leave", 7)]);
    expect(sent.filter((s) => s.method === "POST" && s.path.endsWith("cancel"))).toHaveLength(1);
    expect(html()).toContain("Cancelled: Casual, 24 Dec");
    expect(html()).toContain("[dash.none]");
  });

  it("apply for leave: the form's address on this site", async () => {
    const { store } = await signedIn({ "POST /me/leave": [{ url: "https://www.anrilaitech.com/attendance/l/LEAVE1" }] });
    expect(await store.apply()).toBe("/attendance/l/LEAVE1");
  });

  it("apply when leave was switched off meanwhile: the API's words", async () => {
    const { store, html } = await signedIn({ "POST /me/leave": [[403, { detail: "Leave is switched off." }]] });
    expect(await store.apply()).toBeNull();
    expect(html()).toContain("Leave is switched off.");
  });

  it("401 while using it, or closing it: the ended page from the last texts, and nothing of theirs is left", async () => {
    for (const end of [
      (s: DashboardStore) => s.show("2026-11", ""),
      async (s: DashboardStore) => s.close(),
    ]) {
      storage.clear();
      const { store, html } = await signedIn({ "GET /me?month=2026-11&day=": [[401, { detail: "ended" }]] });
      await end(store);
      await settle();
      expect(html()).toContain("[dash.ended]");
      expect(html()).toContain("[dash.endedP]");
      expect(html()).not.toContain("Asha · December");
      expect(storage.size).toBe(0);
    }
  });

  it("no internet while moving about: keeps what is shown and says so", async () => {
    const { store, html } = await signedIn({ "GET /me?month=2026-11&day=": ["no internet"] });
    await store.show("2026-11", "");
    expect(html()).toContain("Asha · December 2026");
    expect(html()).toContain("Cannot connect.");
  });
});

const DETAIL: DayDetail = {
  title: "Wed, 2 Dec · details",
  lines: [{ label: "Status", value: "Late by 12 min", tone: "warn" }],
  marks: [{ id: 41, title: "In 9:12 AM", status: "Late", review: "needs_review", review_text: "Waiting for review", map: "https://maps.google.com/?q=11,77",
    where: "40 m from office · GPS ±12 m", checks: "Office internet ✓", flags: "Weak location", selfie: true }],
  breaks: [], checks: [{ label: "11:00 AM", value: "Answered", tone: "" }], requests: [], note: "",
};

describe("a day's details", () => {
  it("shows its lines, marks and surprise checks", async () => {
    const { html } = await signedIn({ [ME]: [home({ day: "2026-12-02", detail: DETAIL })] });
    for (const text of ["Wed, 2 Dec · details", "Late by 12 min", "[day.marks]", "In 9:12 AM", "Waiting for review", "40 m from office", "[day.map]",
      "[day.flags]: Weak location", "[day.sc]", "Answered", 'aria-pressed="true"']) {
      expect(html()).toContain(text);
    }
    expect(html()).not.toContain("[day.breaks]");
  });

  it("a selfie is fetched with the session", async () => {
    const photo = new Blob(["jpeg"], { type: "image/jpeg" });
    const { store, sent } = await signedIn({ "GET /me/selfie/41": [photo] });
    expect(await store.selfie(41)).toBeInstanceOf(Blob);
    expect(sent.at(-1)).toMatchObject({ path: "/me/selfie/41", session: "S1" });
  });

  it("a selfie after the session ended: none, and the page says it ended", async () => {
    const { store, html } = await signedIn({ "GET /me/selfie/41": [[401, { detail: "ended" }]] });
    expect(await store.selfie(41)).toBeNull();
    expect(html()).toContain("[dash.ended]");
  });
});
