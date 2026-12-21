import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ScreenView, growing } from "./OfficeScreen";
import { ScreenStore } from "./screenState";
import { fakeApi } from "./testing";

beforeEach(() => void vi.useFakeTimers());
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const SVG = '<svg width="410" height="410" class="segno"><g transform="scale(10)"><path d="M0 0h41v41h-41z"/></g></svg>';
const on = (code: string, next_in = 12) => ({ state: "on", company: "Acme", office: "HQ", code, svg: SVG, next_in, time: "09:00 AM" });

function screen(answers: unknown[]) {
  const sent = fakeApi({ "GET /screen/7-key": answers as never });
  const store = new ScreenStore("7-key");
  store.start();
  return { store, sent, html: () => renderToStaticMarkup(<ScreenView state={store.get()} />) };
}

describe("the office screen", () => {
  it("shows the QR (made to grow with the screen) and the code, and asks again when the code changes", async () => {
    const { sent, html } = screen([on("482913"), on("100200", 30)]);
    await vi.advanceTimersByTimeAsync(0);
    for (const text of ["Acme · HQ", "482913", "CODE 482913", "09:00 AM", '<svg viewBox="0 0 410 410" class="segno">']) expect(html()).toContain(text);
    await vi.advanceTimersByTimeAsync(12_200);
    expect(sent).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(200);
    expect(sent).toHaveLength(2);
    expect(html()).toContain("100200");
  });

  it("no WhatsApp number: says where to set it", async () => {
    const { html } = screen([{ ...on("482913"), svg: null }]);
    await vi.advanceTimersByTimeAsync(0);
    expect(html()).toContain("Set the attendance WhatsApp number in Settings");
  });

  it("keeps the last code through short network trouble, tries every 5 seconds forever, then says it cannot connect", async () => {
    const { sent, html } = screen([on("482913", 10), "no internet"]);
    await vi.advanceTimersByTimeAsync(10_300 + 60_000);
    expect(html()).toContain("482913");
    await vi.advanceTimersByTimeAsync(45_000);
    expect(html()).toContain("Cannot connect.");
    expect(html()).not.toContain("482913");
    const before = sent.length;
    await vi.advanceTimersByTimeAsync(3600_000);
    expect(sent.length - before).toBe(720);
  });

  it("comes back by itself after the network does", async () => {
    const { html } = screen(["no internet", "no internet", on("111222")]);
    await vi.advanceTimersByTimeAsync(0);
    expect(html()).toContain("Cannot connect.");
    await vi.advanceTimersByTimeAsync(10_000);
    expect(html()).toContain("111222");
  });

  it.each([
    [{ state: "off", company: "Acme", office: "HQ" }, "turned off for this office"],
    [{ state: "old" }, "This office screen link is old"],
  ])("%o: says so and keeps asking every 30 seconds", async (answer, text) => {
    const { sent, html } = screen([answer]);
    await vi.advanceTimersByTimeAsync(0);
    expect(html()).toContain(text);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(sent).toHaveLength(3);
  });

  it("stops asking when the page is closed", async () => {
    const { store, sent } = screen([on("482913")]);
    await vi.advanceTimersByTimeAsync(0);
    store.stop();
    await vi.advanceTimersByTimeAsync(120_000);
    expect(sent).toHaveLength(1);
  });

  it("growing leaves an svg that already has a viewBox alone", () => {
    expect(growing('<svg viewBox="0 0 4 4"/>')).toBe('<svg viewBox="0 0 4 4"/>');
  });
});
