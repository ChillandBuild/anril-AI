import path from "node:path";
import { expect, request as playwrightRequest, test as base, type Page } from "@playwright/test";
import { PASSWORD, TENANT_A, TENANT_B } from "./constants.mjs";

export { PASSWORD, TENANT_A, TENANT_B, expect };
export const API = "http://127.0.0.1:8765";
export const AUTH = "http://127.0.0.1:8799";
const SHOTS = path.resolve(__dirname, "../../../offline-baseline/browser-signed-in");

// Every page fails its test if it tries to reach anything but loopback.
export const test = base.extend<{ loopbackOnly: void }>({
  loopbackOnly: [
    async ({ context }, use) => {
      const outside: string[] = [];
      await context.route(
        (url) => url.protocol.startsWith("http") && url.hostname !== "127.0.0.1",
        (route) => {
          outside.push(new URL(route.request().url()).origin);
          return route.abort();
        },
      );
      await use();
      expect(outside, "requests that tried to leave loopback").toEqual([]);
    },
    { auto: true },
  ],
});

export async function shot(page: Page, name: string) {
  await page.screenshot({ path: path.join(SHOTS, `${name}.png`), fullPage: true, animations: "disabled" });
}

/** The real /login form: no cookie or storage injection. */
export async function signIn(page: Page, email: string) {
  await page.goto("/login");
  await page.locator("#email").fill(email);
  await page.locator("#password").fill(PASSWORD);
  await page.locator('button[type="submit"]').click();
  await page.waitForURL(/\/dashboard/);
}

export async function operatorSignIn(page: Page, email: string) {
  await page.goto("/operator/login");
  await page.locator('input[type="email"]').fill(email);
  await page.locator('input[type="password"]').fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
}

export async function pick(page: Page, triggerId: string, option: string | RegExp) {
  await page.locator(`#${triggerId}`).click();
  await page.getByRole("option", { name: option }).click();
  await expect(page.locator(`#${triggerId}`)).toContainText(option);
}

export async function apiAs(email: string) {
  const anonymous = await playwrightRequest.newContext();
  const res = await anonymous.post(`${AUTH}/auth/v1/token?grant_type=password`, { data: { email, password: PASSWORD } });
  expect(res.ok()).toBeTruthy();
  const { access_token } = await res.json();
  await anonymous.dispose();
  return playwrightRequest.newContext({ baseURL: API, extraHTTPHeaders: { Authorization: `Bearer ${access_token}` } });
}

/** Read straight from the runtime config store (harness-only route). */
export async function stored(page: Page, agent: string, tenant: string = TENANT_A) {
  const res = await page.request.get(`${API}/__e2e/agent-config?tenant=${tenant}&agent=${agent}`);
  expect(res.ok()).toBeTruthy();
  return (await res.json()).config;
}
