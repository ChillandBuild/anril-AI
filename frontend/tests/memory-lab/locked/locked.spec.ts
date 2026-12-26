import { expect, test } from "@playwright/test";
import { LAB_SECTIONS } from "../../../app/developer/(memory-lab)/memory-lab/sections";
import { DATA, RSC, pageOnly } from "../probe";

const SKIP_MIDDLEWARE = { "x-middleware-subrequest": "middleware:middleware:middleware:middleware:middleware" };

for (const [port, what, status, marker] of [
  [3418, "switched off", 404, "NEXT_NOT_FOUND"],
  [3419, "offline mode on a production build", 404, "NEXT_NOT_FOUND"],
  [3420, "developer mode without a login", 307, "NEXT_REDIRECT;replace;/developer/login"],
] as const) {
  for (const { slug, label } of [...LAB_SECTIONS, {slug:"live", label:"Live events"}]) {
    test(`${what}: ${label} shows nothing`, async ({ request }) => {
      const url = `http://127.0.0.1:${port}/developer/memory-lab${slug ? `/${slug}` : ""}?tenant=kelir&run=demo-kelir-ninai`;
      for (const headers of [{}, SKIP_MIDDLEWARE]) {
        const res = await request.get(url, { headers, maxRedirects: 0 });
        expect(res.status()).toBe(status);
        expect(await res.text()).not.toMatch(DATA);
      }
      // These answer 200 whatever happens, so the body is what counts: the refusal, and no data.
      for (const headers of [RSC, pageOnly(slug)]) {
        const body = await (await request.get(url, { headers, maxRedirects: 0 })).text();
        expect(body).toContain(marker);
        expect(body).not.toMatch(DATA);
      }
    });
  }
}

for (const port of [3418,3419,3420]) {
  test("live reader stays off on " + port, async ({request}) => {
    const response = await request.get("http://127.0.0.1:" + port + "/developer/memory-lab/live/events?tenant_id=a");
    expect(response.status()).toBe(404);
    expect(response.headers()["cache-control"]).toContain("no-store");
    expect(await response.json()).toEqual({});
  });
}
