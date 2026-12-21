import { vi } from "vitest";
import type { CheckPage, Home, LeavePage, LinkPage } from "@/lib/attendancePublic";

export interface Sent {
  method: string;
  path: string;
  body: unknown;
  session?: string;
}

type Answer = object | null | "no internet" | Promise<object>;

/** A pretend API: answers["POST /check/T"] = its answers in turn (the last one repeats); [status, body] for a refusal. */
export function fakeApi(answers: Record<string, Answer[]>): Sent[] {
  const sent: Sent[] = [];
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    const path = url.split("/api/v1/public/attendance")[1];
    const headers = init.headers as Record<string, string>;
    sent.push({ method: init.method ?? "GET", path, body: init.body ? JSON.parse(String(init.body)) : undefined, session: headers["X-Staff-Session"] });
    const queue = answers[`${init.method} ${path}`];
    if (!queue) throw new Error(`not expected: ${init.method} ${path}`);
    const answer = await (queue.length > 1 ? queue.shift() : queue[0]);
    if (answer === "no internet") throw new TypeError("Failed to fetch");
    const [status, body] = Array.isArray(answer) ? answer : [200, answer];
    return body instanceof Blob ? new Response(body, { status }) : Response.json(body, { status });
  });
  return sent;
}

/** Let the answers arrive. */
export const settle = () => new Promise((resolve) => setTimeout(resolve, 5));

/** An answer that comes when we say so. */
export function later<T extends object>() {
  let answer: (value: T) => void = () => {};
  const promise = new Promise<T>((resolve) => { answer = resolve; });
  return { promise, answer };
}

export const checkPage = (change: Partial<CheckPage> = {}): CheckPage => ({
  state: "open", kind: "in", lang: "en", title: "Check in", name: "Asha", company: "Acme", selfie: true, field: false,
  checks: [
    { id: "loc", icon: "⏳", text: "Inside office: checking…" }, { id: "net", icon: "✅", text: "Office internet · Match" },
    { id: "link", icon: "✅", text: "Fresh link" }, { id: "selfie", icon: "⏳", text: "Selfie: take it below" },
  ],
  texts: {
    take: "TAKE", retake: "RETAKE", camera: "ALLOW CAMERA", locating: "LOCATING", finding: "FINDING {m} {n}/{of}", found: "FOUND {m}",
    again: "AGAIN", allow_location: "ALLOW LOCATION", location_ok: "LOCATION OK {m}", selfie: "SELFIE BELOW", selfie_ok: "SELFIE TAKEN",
    note: "NOTE", sending: "SENDING", close: "CLOSE", no_internet: "NO INTERNET", wifi: " · WIFI", send: "SEND",
  },
  ...change,
});

export const leavePage = (change: Partial<LeavePage> = {}): LeavePage => ({
  state: "open", lang: "en", title: "Ask for leave", name: "Asha", company: "Acme", balances: ["Casual: 5 of 12 left"],
  types: ["Casual", "Sick"], today: "2026-12-22", earliest: "2026-12-15",
  texts: {
    year: "YEAR", type: "TYPE", from: "FROM", to: "TO", half: "HALF", full: "FULL", first: "FIRST", second: "SECOND", reason: "REASON",
    example: "e.g. fever", send: "SEND", close: "CLOSE", no_internet: "NO INTERNET",
  },
  ...change,
});

export const link = (change: Partial<LinkPage> = {}): LinkPage => ({
  state: "ready", lang: "en", title: "My dashboard", hello: "Hi Asha", text: "Tap the button.", button: "OPEN", ...change,
});
export const endedLink = link({ state: "ended", title: "CLOSED", text: "ASK AGAIN", hello: "", button: "" });

const WORDS = [
  "dash.title", "dash.cal", "dash.bal", "dash.lv", "dash.rq", "dash.salary", "dash.apply", "dash.applyP", "dash.cancel", "dash.logout",
  "dash.none", "dash.type", "dash.left", "dash.taken", "dash.ended", "dash.endedP", "cal.prev", "cal.next", "day.pick", "day.marks",
  "day.map", "day.selfie", "day.flags", "day.breaks", "day.sc", "day.req",
];

export const home = (change: Partial<Home> = {}): Home => ({
  lang: "en", company: "Acme", name: "Asha", hello: "Hi Asha", note: "Acme · only you", month: "2026-12", day: null,
  calendar: {
    title: "Asha · December 2026", weekdays: ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], lead: 1, prev: "2026-11", next: null,
    cells: [
      { day: "2026-12-01", n: 1, kind: "present", code: "P", title: "Present", flag: false },
      { day: "2026-12-02", n: 2, kind: "late", code: "L", title: "Late by 12 min", flag: true },
      { day: "2026-12-03", n: 3, kind: null, code: "", title: "", flag: false },
    ],
    legend: [{ kind: "present", label: "Present" }, { kind: "flag", label: "Flagged" }],
  },
  detail: null,
  balance: { year: "2026", rows: [{ type: "Casual", left: 5, taken: 7 }, { type: "Comp-off", left: null, taken: 0 }], loss_of_pay: "" },
  can_apply: true,
  leaves: [{ id: 7, type: "Casual", dates: "24 Dec", status_text: "Waiting", can_cancel: true }],
  requests: [{ id: 9, what: "Permission", reason: "bank", status_text: "Approved", can_cancel: false }],
  salary: null,
  texts: Object.fromEntries(WORDS.map((word) => [word, `[${word}]`])),
  ...change,
});
