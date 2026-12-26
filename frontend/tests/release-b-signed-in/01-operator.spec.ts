import { API, TENANT_A, apiAs, expect, operatorSignIn, shot, test } from "./helpers";

test("operator sets client A's AI & memory policy and it persists", async ({ page }) => {
  await operatorSignIn(page, "admin@e2e.test");
  await page.waitForURL(/\/operator\/attention/);
  await page.goto("/operator/clients");
  await expect(page.getByText("Business A Traders").first()).toBeVisible();
  await shot(page, "01-operator-client-list");

  await page.goto(`/operator/client/${TENANT_A}?section=ai-policy`);
  await expect(page.getByRole("heading", { name: "Admin AI & Memory Policy" })).toBeVisible();
  await shot(page, "02-operator-policy-before");

  const allow = async (name: string) => {
    const box = page.getByRole("checkbox", { name, exact: true });
    await box.check();
  };
  await allow("Allow DeepSeek V4.1 Flash 1214 as reply model");
  await allow("Allow GPT-6 Luna Standard as writer model");
  await allow("Allow Claude Haiku 5.5 as reply model");
  await allow("Allow Claude Sonnet 5.5 as reply model");
  await allow("Allow Claude Haiku 5.5 as writer model");
  await expect(page.locator("label").filter({ hasText: "Ninai Unified" })).toHaveCount(0);
  for (const preset of ["Economy", "Claude"]) {
    await page.locator("label").filter({ hasText: new RegExp(`^${preset}`) }).getByRole("checkbox").check();
  }
  const toggles = ["Extraction timing edits", "Specialised writers (Ninai)", "Fallback chains", "Retention day edits", "Customer settings", "AI and memory runtime"];
  for (const name of toggles) await page.getByRole("switch", { name, exact: true }).click();
  await page.locator("#spend-daily").fill("2.50");
  await page.locator("#spend-monthly").fill("40");
  await page.locator("#max-retention-memory").fill("365");
  await page.locator("#max-retention-chat").fill("90");
  await page.getByRole("switch", { name: "Enable credit fallback" }).click();
  await shot(page, "03-operator-policy-edited");
  await page.getByRole("button", { name: /save/i }).first().click();
  await expect(page.getByText(/AI & Memory Policy saved \(v\d+\)/)).toBeVisible();
  await shot(page, "04-operator-policy-saved");

  await page.reload();
  await expect(page.getByRole("heading", { name: "Admin AI & Memory Policy" })).toBeVisible();
  await expect(page.getByRole("checkbox", { name: "Allow Claude Haiku 5.5 as reply model" })).toBeChecked();
  await expect(page.getByRole("checkbox", { name: "Allow Claude Haiku 5.5 as writer model" })).toBeChecked();
  for (const name of [...toggles, "Enable credit fallback"]) {
    await expect(page.getByRole("switch", { name, exact: true })).toHaveAttribute("aria-checked", "true");
  }
  await expect(page.locator("#spend-daily")).toHaveValue(/^2\.50?/);
  await expect(page.locator("#spend-monthly")).toHaveValue(/^40/);
  await expect(page.locator("#max-retention-memory")).toHaveValue("365");
  await expect(page.locator("#max-retention-chat")).toHaveValue("90");
  await shot(page, "05-operator-policy-after-reload");

  const res = await page.request.get(`${API}/__e2e/policy?tenant=${TENANT_A}`);
  const { policy } = await res.json();
  expect(policy.allowed_engines).toEqual(["mem0_oss"]);
  expect(policy.allowed_reply_models).toEqual(expect.arrayContaining(["anthropic/claude-haiku-5.5", "anthropic/claude-sonnet-5.5"]));
  expect(policy.allowed_writer_models).toContain("anthropic/claude-haiku-5.5");
  expect(policy.daily_limit_usd_pico).toBe(2_500_000_000_000);
  expect(policy.monthly_limit_usd_pico).toBe(40_000_000_000_000);
  expect(policy.max_retention_memory_days).toBe(365);
  expect(policy.max_retention_chat_days).toBe(90);
  expect(policy.credit_fallback_enabled).toBe(true);
  expect(policy.allow_fallbacks).toBe(true);
  expect(policy.settings_enabled).toBe(true);
  expect(policy.runtime_enabled).toBe(true);

  // Cross-agent sharing is not offered on screen, and the API refuses it.
  await expect(page.getByRole("switch", { name: "Cross-agent memory sharing" })).toHaveCount(0);
  const admin = await apiAs("admin@e2e.test");
  const url = `/api/v1/operator/clients/${TENANT_A}/ai-policy`;
  // PUT refuses unknown keys, so send back only what it accepts.
  const accepted = ["allowed_reply_models", "allowed_writer_models", "allowed_engines", "allowed_presets"];
  const data = Object.fromEntries(accepted.map((key) => [key, policy[key]]));
  const refused = await admin.put(url, { data: { ...data, expected_version: policy.policy_version, allow_sharing: true } });
  expect(refused.status()).toBe(409);
  expect((await refused.json()).detail.code).toBe("sharing_not_available");
  await admin.dispose();
});
