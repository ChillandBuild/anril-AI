import type { Page } from "@playwright/test";
import { API, TENANT_A, apiAs, expect, pick, shot, signIn, stored, test } from "./helpers";

test.describe.configure({ mode: "default" });

let agentId = ""; // the agent owner A creates through the UI in the first test

async function openAiTab(page: Page, id: string) {
  await page.goto(`/dashboard/agents/characters/${id}`);
  await page.getByRole("tab", { name: "AI & Memory Settings" }).click();
  await expect(page.locator("#agent-reply-model")).toBeVisible();
}

const saveButton = (page: Page) => page.getByRole("button", { name: "Save AI settings" });

async function save(page: Page) {
  await saveButton(page).click();
  await expect(page.getByText(/AI & memory settings saved \(v\d+\)/)).toBeVisible();
}


async function reloadTab(page: Page) {
  await page.reload();
  await page.getByRole("tab", { name: "AI & Memory Settings" }).click();
  await expect(page.locator("#agent-reply-model")).toBeVisible();
}

// New agents get their own AI settings, and so the settings tab, only when the client is opted in (off by default).
async function rolloutEnabled(page: Page): Promise<boolean> {
  const res = await page.request.get(`${API}/__e2e/policy?tenant=${TENANT_A}`);
  return Boolean((await res.json()).policy?.release_b_rollout_enabled);
}

/** The admin's own API, keeping every other saved setting: omitted fields would go back to their defaults. */
async function setAccess(enabled: boolean) {
  const admin = await apiAs("admin@e2e.test");
  const url = `/api/v1/operator/clients/${TENANT_A}/ai-policy`;
  const current = await (await admin.get(url)).json();
  // Read-only fields of the stored policy are left out of the update.
  const settings = { ...current };
  for (const key of ["tenant_id", "policy_version", "updated_by", "updated_at", "configured"]) delete settings[key];
  const { policy_version, configured } = current;
  const res = await admin.put(url, {
    data: { ...settings, release_b_rollout_enabled: enabled, settings_enabled: enabled, runtime_enabled: enabled, expected_version: configured ? policy_version : 0 },
  });
  expect(res.status(), await res.text()).toBe(200);
  await admin.dispose();
}

test("without the rollout opt-in a new agent has no AI & Memory Settings tab", async ({ page }) => {
  await setAccess(false);
  expect(await rolloutEnabled(page)).toBe(false);
  await signIn(page, "owner-a@e2e.test");
  const owner = await apiAs("owner-a@e2e.test");
  const made = await owner.post("/api/v1/companions", { data: { name: "No Rollout Ravi" } });
  expect(made.ok(), await made.text()).toBeTruthy();
  const { id } = await made.json();
  await owner.dispose();
  expect(await stored(page, id)).toBeNull();
  const config = page.waitForResponse((r) => r.url().endsWith(`/companions/${id}/config`));
  await page.goto(`/dashboard/agents/characters/${id}`);
  await (await config).finished();
  await page.waitForLoadState("networkidle");
  await expect(page.getByRole("tab", { name: "Knowledge" })).toBeVisible();
  await expect(page.getByRole("tab", { name: "AI & Memory Settings" })).toHaveCount(0);
  // Removed again: 03-isolation probes owner A's first agent, which must be one that has settings.
  const cleanup = await apiAs("owner-a@e2e.test");
  expect((await cleanup.delete(`/api/v1/companions/${id}`)).status()).toBe(204);
  await cleanup.dispose();
});

test("owner A creates an agent with explicitly selected models", async ({ page }) => {
  await setAccess(true);
  expect(await rolloutEnabled(page)).toBe(true);
  await signIn(page, "owner-a@e2e.test");
  await page.goto("/dashboard/agents/characters");
  await page.getByRole("button", { name: "New character" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await pick(page, "new-memory_engine_id", /Mem0/);
  await pick(page, "new-memory_writer_model_id", /GPT-6 Luna Standard/);
  await pick(page, "new-reply_model_id", /DeepSeek V4\.1 Flash/);
  await dialog.getByRole("button", { name: "Create", exact: true }).click();
  await page.waitForURL(/\/dashboard\/agents\/characters\/[0-9a-f-]{36}/);
  agentId = page.url().split("/").pop()!.split("?")[0];
  await page.getByRole("tab", { name: "AI & Memory Settings" }).click();
  await expect(page.locator("#agent-memory-engine")).toContainText("Mem0");
  await expect(page.locator("#agent-reply-model")).toContainText("DeepSeek V4.1 Flash");
  await expect(page.locator("#agent-writer-model")).toContainText("GPT-6 Luna Standard");
  await shot(page, "06-customer-new-agent-selected");
  const config = await stored(page, agentId);
  expect(config).toMatchObject({ engine: "mem0_oss", reply_model_id: "deepseek/deepseek-v4.1-flash-1214", writer_model_id: "openai/gpt-6-luna" });
});

test("owner A changes preset, reply and writer model; values survive reload", async ({ page }) => {
  expect(agentId, "needs the agent from the first test").toBeTruthy();
  await signIn(page, "owner-a@e2e.test");
  await openAiTab(page, agentId);
  await pick(page, "agent-preset", /^Claude/);
  await shot(page, "07-customer-preset-claude-draft");
  await save(page);
  expect((await stored(page, agentId)).preset_id).toBe("claude");

  await pick(page, "agent-reply-model", /Claude Haiku 5\.5/);
  await pick(page, "agent-writer-model", /Claude Haiku 5\.5/);
  await shot(page, "08-customer-models-edited");
  await save(page);
  await shot(page, "09-customer-models-saved");
  await reloadTab(page);
  await expect(page.locator("#agent-reply-model")).toContainText("Claude Haiku 5.5");
  await expect(page.locator("#agent-writer-model")).toContainText("Claude Haiku 5.5");
  await shot(page, "10-customer-models-after-reload");
  expect(await stored(page, agentId)).toMatchObject({
    reply_model_id: "anthropic/claude-haiku-5.5",
    writer_model_id: "anthropic/claude-haiku-5.5",
  });
});

test("owner A disables then re-enables memory, saving each time", async ({ page }) => {
  await signIn(page, "owner-a@e2e.test");
  await openAiTab(page, agentId);
  const toggle = page.getByRole("switch", { name: "Toggle long-term memory" });
  for (const [expected, label] of [["false", "11-customer-memory-off"], ["true", "12-customer-memory-on"]]) {
    await toggle.click();
    await expect(toggle).toHaveAttribute("aria-checked", expected);
    await save(page);
    await reloadTab(page);
    await expect(toggle).toHaveAttribute("aria-checked", expected);
    await shot(page, `${label}-after-reload`);
    expect((await stored(page, agentId)).memory_enabled).toBe(expected === "true");
  }
});

test("owner A cannot select Ninai: Mem0 is the only engine offered", async ({ page }) => {
  await signIn(page, "owner-a@e2e.test");
  await openAiTab(page, agentId);
  await page.locator("#agent-memory-engine").click();
  await expect(page.getByRole("option", { name: /Mem0/ })).toHaveCount(1);
  await expect(page.getByRole("option", { name: /Ninai|Card/ })).toHaveCount(0);
  await page.keyboard.press("Escape");
  expect((await stored(page, agentId)).engine).toBe("mem0_oss");
});

// The Ninai edit flow (specialised writers, extraction timing) is tested on feat/ninai. Here a Ninai agent cannot exist.
test("Ninai agent cannot be seeded on the Mem0 production branch", async ({ page }) => {
  const seeded = await page.request.post(`${API}/__e2e/seed-agent?tenant=${TENANT_A}&kind=ninai`);
  expect(seeded.status()).toBe(422);
});

test("legacy agent (seeded): owner A previews the migration without changing anything", async ({ page }) => {
  await signIn(page, "owner-a@e2e.test");
  const seeded = await page.request.post(`${API}/__e2e/seed-agent?tenant=${TENANT_A}&kind=legacy`);
  const { agent_id } = await seeded.json();
  await page.goto(`/dashboard/agents/characters/${agent_id}`);
  // Legacy settings are read-only until an explicit migration.
  await expect(page.getByText("Legacy memory engine pinned")).toBeVisible();
  await page.getByRole("tab", { name: "AI & Memory Settings" }).click();
  await expect(page.getByText(/verified migration is required/)).toBeVisible();
  await page.getByRole("button", { name: "Preview migration" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Legacy Lakshmi");
  await shot(page, "16-customer-migration-preview-open");
  const previewed = page.waitForResponse((r) => r.url().endsWith("/config/migration/preview"));
  await dialog.getByRole("button", { name: /run dry run/i }).click();
  const { migration_id } = await (await previewed).json();
  await expect(dialog.getByRole("button", { name: "Confirm preview read" })).toBeVisible();
  await shot(page, "17-customer-migration-preview-result");
  await dialog.getByRole("checkbox").check();
  await expect(dialog.getByRole("button", { name: "Confirm preview read" })).toBeEnabled();
  // Confirming closes the preview and says plainly that nothing moved (running a migration isn't available).
  await dialog.getByRole("button", { name: "Confirm preview read" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByText("Moving memories to the new engine isn't available yet")).toBeVisible();
  await shot(page, "17b-customer-migration-preview-confirmed");
  // An Anril admin tries to approve that exact plan with its retrieval probes. Approval runs the same
  // preflight as the copy (24 Dec), so a plan that cannot run is refused here: no approval exists to execute.
  const admin = await apiAs("admin@e2e.test");
  const base = `/api/v1/operator/clients/${TENANT_A}/agents/${agent_id}/migrations/${migration_id}`;
  const { fingerprint } = await (await admin.get(`${base}/fingerprint`)).json();
  const probes = [{ probe_id: "p1", client_id: "visitor-1", query: "name", expected_record_ids: ["r1"] }];
  const approval = await admin.post(`${base}/approval`, { data: { fingerprint, probes } });
  expect(approval.status()).toBe(409);
  const refused = (await approval.json()).detail;
  expect(refused.code).toBe("migration_preflight_failed");
  expect(refused.reasons).toEqual(expect.arrayContaining(["destination_settings_not_staged"]));
  expect(refused.message).toBe("Nothing was changed or spent.");
  const executed = await admin.post(`${base}/execute`, { data: { approval_id: "never-approved" } });
  expect(executed.status()).not.toBe(200);
  await admin.dispose();
  expect(await stored(page, agent_id)).toBeNull();
});
