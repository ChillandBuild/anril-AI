import { test as base, expect } from "@playwright/test";

/** Blocks every request that leaves this computer, and fails the test that tried one or logged a page error. */
export const test = base.extend<{ guard: void }>({
  guard: [async ({ page }, use) => {
    const outside: string[] = [];
    const errors: string[] = [];
    await page.route("**/*", (route) => {
      const url = new URL(route.request().url());
      if (["data:", "blob:"].includes(url.protocol) || (url.hostname === "127.0.0.1" && url.port === "3417")) return route.continue();
      outside.push(route.request().url());
      return route.abort();
    });
    page.on("pageerror", (e) => errors.push(e.message));
    page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
    await use();
    expect(outside, "requests to outside addresses").toEqual([]);
    expect(errors, "page errors").toEqual([]);
  }, { auto: true }],
});
export { expect };

export const HOME = "/developer/memory-lab";
export const lab = (slug: string, q: Record<string, string> = {}) => `${HOME}${slug ? `/${slug}` : ""}?${new URLSearchParams(q)}`;
