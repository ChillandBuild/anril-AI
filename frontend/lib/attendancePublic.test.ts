import { afterEach, describe, expect, it, vi } from "vitest";
import { PublicApiError, attendance, sentenceOf } from "./attendancePublic";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const answer = (status: number, body: unknown) => {
  const fetch = vi.fn(async () => Response.json(body, { status }));
  vi.stubGlobal("fetch", fetch);
  return fetch as unknown as ReturnType<typeof vi.fn>;
};
const caught = (work: Promise<unknown>) => work.then(() => null, (error: unknown) => error as PublicApiError);

describe("attendance API client", () => {
  it("sends no login, no cookies, no address of the page, and keeps nothing", async () => {
    const fetch = answer(200, { state: "open" });
    await attendance.checkPage("to/ken");
    const [url, init] = fetch.mock.calls[0];
    expect(url).toMatch(/\/api\/v1\/public\/attendance\/check\/to%2Fken$/);
    expect(init).toMatchObject({ method: "GET", headers: {}, cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer" });
  });

  it("sends the staff session only where it is needed", async () => {
    const fetch = answer(200, {});
    await attendance.home("SEALED", "2026-12", "");
    expect(fetch.mock.calls[0][0]).toMatch(/\/me\?month=2026-12&day=$/);
    expect(fetch.mock.calls[0][1].headers).toEqual({ "X-Staff-Session": "SEALED" });
  });

  it.each([
    [429, { detail: "Too many people at once." }, "Too many people at once."],
    [403, { detail: "Switched off." }, "Switched off."],
    [401, { detail: "ended" }, ""],
    [404, { detail: "Not found" }, ""],
    [500, { detail: "Internal server error" }, ""],
    [429, { detail: [{ msg: "x" }] }, ""],
  ])("%s keeps only words meant for the person", async (status, body, sentence) => {
    answer(status, body);
    const error = await caught(attendance.linkPage("SECRET"));
    expect(error).toMatchObject({ status, sentence });
    expect(String(error)).not.toContain("SECRET");
  });

  it("no internet, or an answer that is not JSON, is status 0", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Failed to fetch"); }));
    expect(await caught(attendance.checkPage("T"))).toMatchObject({ status: 0, sentence: "" });
    vi.stubGlobal("fetch", vi.fn(async () => new Response("<html>")));
    expect(await caught(attendance.checkPage("T"))).toMatchObject({ status: 0 });
    expect(sentenceOf(new Error("x"))).toBe("");
  });

  it("gives up on an answer that never comes", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", vi.fn((_url: string, { signal }: RequestInit) =>
      new Promise((_ok, no) => signal?.addEventListener("abort", () => no(new Error("aborted"))))));
    const waiting = caught(attendance.screen("T"));
    await vi.advanceTimersByTimeAsync(15_000);
    expect(await waiting).toMatchObject({ status: 0 });
  });
});
