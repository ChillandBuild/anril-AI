import { TENANT_A, apiAs, expect, operatorSignIn, shot, signIn, test } from "./helpers";

async function agentOfOwnerA() {
  const api = await apiAs("owner-a@e2e.test");
  const res = await api.get("/api/v1/companions");
  expect(res.ok()).toBeTruthy();
  const list: { id: string; name: string }[] = (await res.json()).companions;
  await api.dispose();
  expect(list.length, "business A must already have an agent from 02-customer").toBeGreaterThan(0);
  return { first: list[0], all: list };
}

test("owner B cannot see business A's agent, on screen or through the API", async ({ page }) => {
  const { first: agent, all } = await agentOfOwnerA();
  await signIn(page, "owner-b@e2e.test");
  await page.goto("/dashboard/agents/characters");
  await expect(page.getByRole("button", { name: "Business B Clinic" })).toBeVisible();
  await expect(page.getByRole("button", { name: "New character" })).toBeEnabled();
  // By link, not by name: a fresh agent is called "New character", the same words as the create button.
  for (const mine of all) await expect(page.locator(`a[href$="${mine.id}"]`)).toHaveCount(0);
  await expect(page.getByText("Legacy Lakshmi")).toHaveCount(0);
  await shot(page, "18-isolation-owner-b-empty-list");

  await page.goto(`/dashboard/agents/characters/${agent.id}`);
  await expect(page.getByText("This character doesn't exist or was removed.")).toBeVisible();
  await expect(page.getByRole("tab", { name: "AI & Memory Settings" })).toHaveCount(0);
  await shot(page, "19-isolation-owner-b-direct-link");

  const api = await apiAs("owner-b@e2e.test");
  expect((await api.get(`/api/v1/companions/${agent.id}`)).status()).toBe(404);
  expect((await api.get(`/api/v1/companions/${agent.id}/config`)).status()).toBe(404);
  const patch = await api.patch(`/api/v1/companions/${agent.id}/config`, { data: { expected_version: 1, memory_enabled: false } });
  expect([403, 404]).toContain(patch.status());
  await api.dispose();
});

test("owner A gets no Operator Console and a 403 from the operator policy API", async ({ page }) => {
  await signIn(page, "owner-a@e2e.test");
  await expect(page.getByRole("button", { name: "Business A Traders" })).toBeVisible();
  await operatorSignIn(page, "owner-a@e2e.test");
  await expect(page.getByText("Access denied. This console is for Anril AI admins only.")).toBeVisible();
  await shot(page, "20-isolation-owner-a-operator-denied");
  await page.goto(`/operator/client/${TENANT_A}?section=ai-policy`);
  await page.waitForURL(/\/operator\/login|\/dashboard/);
  await expect(page.getByRole("heading", { name: "Admin AI & Memory Policy" })).toHaveCount(0);
  await shot(page, "21-isolation-owner-a-operator-redirect");

  const api = await apiAs("owner-a@e2e.test");
  expect((await api.get(`/api/v1/operator/clients/${TENANT_A}/ai-policy`)).status()).toBe(403);
  await api.dispose();
});
