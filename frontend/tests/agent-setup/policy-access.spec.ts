import { CHAR_NEW, expect, test } from "./support";
import { operatorSignIn } from "../release-b-signed-in/helpers";

const A = "aaaaaaaa-0000-4000-8000-000000000001";
const B = "bbbbbbbb-0000-4000-8000-000000000002";

test("client access follows the acting tenant and fails closed when unavailable", async ({ page, context, problems }) => {
  let unavailable = false;
  await page.route("**/api/v1/companions/config/access", async route => {
    const tenant = route.request().headers()["x-acting-tenant"];
    await route.fulfill({ status: unavailable ? 503 : 200, headers: { "access-control-allow-origin": "*" }, json: unavailable ? { detail: "unavailable" } : { settings_enabled: tenant === A } });
  });
  problems.allow(/503.*config\/access/);
  await operatorSignIn(page, "admin@e2e.test");
  await page.waitForURL((url) => url.pathname.startsWith("/operator/") && url.pathname !== "/operator/login");
  const open = async (tenant: string) => {
    await context.addCookies([{ name: "anril-acting-tenant", value: tenant, url: "http://127.0.0.1:3431" }]);
    const access = page.waitForResponse(r => r.url().includes("/companions/config/access"));
    await page.goto(`/dashboard/agents/characters/${CHAR_NEW}`);
    await access;
  };
  await open(A);
  await expect(page.getByRole("tab", { name: "AI & Memory Settings" })).toBeVisible();
  await open(B);
  await expect(page.getByRole("tab", { name: "AI & Memory Settings" })).toHaveCount(0);
  unavailable = true;
  await open(A);
  await expect(page.getByRole("tab", { name: "AI & Memory Settings" })).toHaveCount(0);
  await expect(page.getByText("Persona", { exact: true }).first()).toBeVisible();
});

test("operator sees a recoverable message when policy infrastructure is unavailable", async ({ page, problems }) => {
  problems.allow(/503.*ai-policy/);
  problems.allow(/409.*memory\/stuck/);
  await page.route(`**/api/v1/operator/clients/${A}/ai-policy`, route => route.fulfill({ status: 503, json: { detail: "unavailable" } }));
  await operatorSignIn(page, "admin@e2e.test");
  await page.waitForURL((url) => url.pathname.startsWith("/operator/") && url.pathname !== "/operator/login");
  await page.goto(`/operator/client/${A}?section=ai-policy`);
  await expect(page.getByText(/Policy:/)).toBeVisible();
  await expect(page.getByRole("button", { name: /retry/i }).first()).toBeVisible();
});
