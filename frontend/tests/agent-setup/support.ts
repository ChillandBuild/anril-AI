import path from "node:path";
import { expect, test as base, type Locator, type Page, type TestInfo } from "@playwright/test";

export { expect };
export { signIn, pick } from "../release-b-signed-in/helpers";
export const API = `http://127.0.0.1:${process.env.FAKE_API_PORT || 8766}`;
export const CHAR_NEW = "cccccccc-0000-4000-8000-000000000001";
export const CHAR_OLD = "cccccccc-0000-4000-8000-000000000002";

// Harmless here: the stand-in does not serve the dashboard home and shell, and the fake sign-in has no realtime socket.
const SHELL = [
  "connection-status/whatsapp", "analytics/overview", "analytics/ad-performance", "analytics/telecalling", "home/today",
  "home/layout", "first-setup/progress", "chat-handovers/count", "notifications",
].map((p) => `status of 404 (Not Found) [${API}/api/v1/${p}]`);
const HARMLESS = [
  // The operator shell asks for these too; the stand-in does not serve them.
  `status of 404 (Not Found) [${API}/api/v1/operator/attention]`,
  `status of 404 (Not Found) [${API}/api/v1/operator/alerts]`,
  `status of 404 (Not Found) [${API}/api/v1/operator/sms/credit-requests?status=open]`,
  `status of 404 (Not Found) [${API}/api/v1/operator/clients]`,
  ...SHELL,
  "console: notifications load failed Error: Not Found",
  "WebSocket connection to 'ws://127.0.0.1:8799/realtime/v1/websocket",
];

type Call = { method: string; path: string; body: any; status: number; unmatched?: boolean };
type Problems = { list: string[]; allow: (text: RegExp | string) => void };

/** Every test starts from a fresh stand-in, stays on loopback and fails on app errors. */
export const test = base.extend<{ loopbackGuard: void; problems: Problems }>({
  loopbackGuard: [
    async ({ context, request }, use) => {
      await request.post(`${API}/__test/reset`);
      await context.route("**/*", (route) => {
        const host = new URL(route.request().url()).hostname;
        return host === "127.0.0.1" || host === "localhost" ? route.continue() : route.abort();
      });
      await use();
    },
    { auto: true },
  ],
  problems: [
    async ({ page }, use) => {
      const list: string[] = [];
      const allowed: (RegExp | string)[] = [...HARMLESS];
      page.on("pageerror", (e) => list.push(`page error: ${e.message}`));
      page.on("console", (m) => {
        if (m.type() === "error") list.push(`console: ${m.text()} [${m.location().url}]`);
      });
      await use({ list, allow: (t) => allowed.push(t) });
      const bad = list.filter((line) => !allowed.some((a) => (typeof a === "string" ? line.includes(a) : a.test(line))));
      expect(bad, "errors from the app").toEqual([]);
    },
    { auto: true },
  ],
});

export async function calls(page: Page): Promise<Call[]> {
  return (await (await page.request.get(`${API}/__test/log`)).json()).calls;
}
export async function liveSetups(page: Page): Promise<Record<string, any>> {
  return (await (await page.request.get(`${API}/__test/log`)).json()).live;
}
export async function flags(page: Page, value: Record<string, boolean>) {
  await page.request.post(`${API}/__test/flags`, { data: value });
}

export const isMobile = (info: TestInfo) => info.project.name === "mobile";

/** Screenshot to ../screenshots, plus the no-sideways-scroll check on a phone. */
export async function shot(page: Page, info: TestInfo, name: string, focus?: Locator, modelIds = false) {
  if (focus) await focus.evaluate((el) => el.scrollIntoView({ block: el.getBoundingClientRect().height > window.innerHeight * 0.7 ? "start" : "center" }));
  // Window-sized pictures: a full-page one puts the menu and top bar in the middle of a scrolled page.
  await page.screenshot({
    path: path.resolve(info.config.rootDir, "../../../screenshots", `${name}-${info.project.name}.png`),
    animations: "disabled",
  });
  if (isMobile(info)) {
    const wide = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect.soft(wide, `sideways scroll on ${name}`).toBeLessThanOrEqual(0);
  }
  const text = await page.locator("body").innerText();
  // Raw ids are wrong on a client screen; the operator's model table lists them on purpose.
  const raw = modelIds ? [] : ["google/", "openai/", "mem0_oss"];
  for (const word of ["undefined", "Release B", "Mem0 OSS", "Aira", "[object", "NaN", ...raw]) {
    expect.soft(text, `"${word}" on screen (${name})`).not.toContain(word);
  }
}
