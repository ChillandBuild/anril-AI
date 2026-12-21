import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LeaveView } from "./LeaveForm";
import { LeaveStore } from "./leaveState";
import { fakeApi, later, leavePage, settle } from "./testing";

afterEach(() => vi.unstubAllGlobals());

const FORM = { type: "Sick", from_day: "2026-12-22", to_day: "2026-12-23", half: "", reason: "fever" };

async function opened(answers: Parameters<typeof fakeApi>[0]) {
  const sent = fakeApi({ "GET /leave/T": [leavePage()], ...answers });
  const store = new LeaveStore("T");
  store.start();
  await settle();
  return { store, sent, html: () => renderToStaticMarkup(<LeaveView state={store.get()} act={store} />) };
}

describe("the leave form", () => {
  it("shows balances, types, halves and dates from the earliest day allowed", async () => {
    const { html } = await opened({});
    for (const text of ["Ask for leave · Asha", "Casual: 5 of 12 left", "<option>Sick</option>", '<option value="first">FIRST', 'placeholder="e.g. fever"', 'maxLength="200"']) {
      expect(html()).toContain(text);
    }
    expect(html().match(/<input type="date"[^>]*required=""[^>]*min="2026-12-15"[^>]*value="2026-12-22"/g)).toHaveLength(2);
    expect(html()).not.toContain('type="file"');
  });

  it("leaves the balance box out when there is none", async () => {
    const { html } = await opened({ "GET /leave/T": [leavePage({ balances: [] })] });
    expect(html()).not.toContain("YEAR");
  });

  it.each(["used", "expired", "paused", "off"])("%s: only the API's words, no form", async (state) => {
    const { html } = await opened({ "GET /leave/T": [{ state, lang: "en", title: "TITLE", text: "WHY" }] });
    expect(html()).toContain("TITLE");
    expect(html()).toContain("WHY");
    expect(html()).not.toContain("<form");
  });

  it("a double tap sends once; then the answer is shown", async () => {
    const slow = later();
    const { store, sent, html } = await opened({ "POST /leave/T": [slow.promise] });
    const taps = [store.send(FORM), store.send(FORM)];
    expect(html()).toMatch(/<button[^>]*disabled=""[^>]*>SEND</);
    slow.answer({ ok: true, message: "Sent to your manager." });
    await Promise.all(taps);
    expect(sent.filter((s) => s.method === "POST")).toEqual([{ method: "POST", path: "/leave/T", body: FORM, session: undefined }]);
    for (const text of ["📝", "Sent to your manager.", "CLOSE"]) expect(html()).toContain(text);
  });

  it("a mistake can be corrected and sent again", async () => {
    const { store, html } = await opened({ "POST /leave/T": [{ ok: false, retry: true, message: "Pick the dates." }, { ok: true, message: "Sent" }] });
    await store.send(FORM);
    expect(html()).toContain("Pick the dates.");
    expect(html()).toContain("<form");
    await store.send(FORM);
    expect(html()).toContain("Sent");
  });

  it("no answer to Send, and the link is used now: says it was most likely saved, to look on WhatsApp", async () => {
    const { store, sent, html } = await opened({
      "POST /leave/T": ["no internet"], "GET /leave/T": [leavePage(), { state: "used", lang: "en", title: "Used", text: "Send Hi." }],
    });
    await store.send(FORM);
    expect(sent.at(-1)).toMatchObject({ method: "GET", path: "/leave/T" });
    for (const text of ["What you sent was most likely saved.", "Look on WhatsApp for the confirmation."]) expect(html()).toContain(text);
    expect(html()).not.toContain("<form");
  });

  it("no answer to Send and none to the page: the next send's refusal is checked against the page", async () => {
    const { store, html } = await opened({
      "POST /leave/T": [[503, {}], { ok: false, message: "This link has expired or was already used." }],
      "GET /leave/T": [leavePage({ lang: "ta" }), "no internet", { state: "used", lang: "ta", title: "Used", text: "Send Hi." }],
    });
    await store.send(FORM);
    expect(html()).toContain("NO INTERNET");
    expect(html()).toContain("<form");
    await store.send(FORM);
    expect(html()).toContain("பெரும்பாலும் சேமிக்கப்பட்டது");
  });

  it("a final refusal ends the page; no internet does not", async () => {
    const { store, html } = await opened({ "POST /leave/T": ["no internet", { ok: false, message: "Link expired" }] });
    await store.send(FORM);
    expect(html()).toContain("NO INTERNET");
    expect(html()).toContain("<form");
    await store.send(FORM);
    expect(html()).toContain("⚠️");
    expect(html()).toContain("Link expired");
  });
});
