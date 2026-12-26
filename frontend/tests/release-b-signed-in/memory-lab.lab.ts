// Run with playwright.memory-lab-release-b.config.ts. One Mem0 and one Ninai character each save a fact and
// answer from it through the real routes; then the developer reads the traces in Memory Lab v2.
import path from "node:path";
import type { Locator, Page } from "@playwright/test";
import { API, PASSWORD, TENANT_A, apiAs, expect, test } from "./helpers";

const SHOTS = path.resolve(__dirname, "../../../offline-baseline/browser-memory-lab");
const PERSON = "owner-test:22222222-0000-4000-8000-000000000002";
const REPLY_MODEL = "deepseek/deepseek-v4.1-flash-1214";
const WRITER_MODEL = "openai/gpt-6-luna";

async function save(target: Page | Locator, name: string) {
  await target.screenshot({ path: path.join(SHOTS, `${name}.png`), animations: "disabled",
    ...("goto" in target ? { fullPage: true } : {}) });
}

async function converse(page: Page): Promise<void> {
  const setup = await page.request.post(`${API}/__e2e/lab/setup`);
  expect(setup.ok()).toBeTruthy();
  const agents: Record<string, string> = await setup.json();
  const owner = await apiAs("owner-a@e2e.test");
  for (const agent of [agents.mem0_oss]) {  // Mem0 production: the harness seeds no Ninai agent
    const base = `/api/v1/companions/${agent}`;
    const told = await owner.post(`${base}/test-chat`, { data: { message: "FACT[Prefers filter coffee without sugar]" } });
    expect(told.status()).toBe(200);
    const saved = await owner.post(`${base}/test-people/${PERSON}/save-memory`);
    expect(await saved.json()).toEqual({ outcome: "saved", facts: 1 });
    expect((await page.request.post(`${API}/__e2e/lab/run-writer`)).ok()).toBeTruthy();
    const asked = await owner.post(`${base}/test-chat`, { data: { message: "How do I take my coffee?" } });
    expect((await asked.json()).text).toBe("Filter coffee, no sugar.");
    expect((await page.request.post(`${API}/__e2e/lab/run-writer`)).ok()).toBeTruthy();
  }
  await owner.dispose();
}

test("Memory Lab v2 shows real Mem0 traces", async ({ page }) => {
  await converse(page);

  await page.goto("/developer/login");
  await page.locator('input[type="email"]').fill("admin@e2e.test");
  await page.locator('input[type="password"]').fill(PASSWORD);
  await page.locator('button[type="submit"]').click();
  await page.waitForURL((url) => !url.pathname.endsWith("/login"));

  await page.goto("/developer/memory-lab/release-b");
  await page.getByLabel("Client").selectOption(TENANT_A);
  await page.getByRole("button", { name: "Load diagnostics" }).click();
  await expect(page.getByText(`for ${TENANT_A}`)).toBeVisible();
  await expect(page.getByRole("alert").filter({ hasText: /\S/ })).toHaveCount(0);
  await save(page, "01-list-all-engines");

  for (const [n, engine] of [[2, "mem0_oss"]] as const) {  // the Ninai half runs on feat/ninai
    await page.getByLabel("Actual engine").selectOption(engine);
    await page.getByRole("button", { name: "Load diagnostics" }).click();
    await expect(page.getByText(`for ${TENANT_A}`)).toBeVisible();
    const cards = page.getByRole("article");
    await save(page, `0${n}-list-${engine}`);

    const writer = cards.filter({ hasText: "ADD 1 ·" }).first();
    const retrieval = cards.filter({ hasText: "Retrieved evidence: 1" }).first();
    const reply = cards.filter({ hasText: REPLY_MODEL }).first();
    await expect(writer).toContainText(WRITER_MODEL);
    await expect(writer).toContainText("openrouter_standard");
    await expect(writer).toContainText("anril_managed");
    for (const [kind, card] of [["writer", writer], ["retrieval", retrieval], ["reply", reply]] as const) {
      await expect(card).toContainText(`-> ${engine}`);
      await card.locator("summary").click();
      await save(card, `0${n}-detail-${engine}-${kind}`);
    }
  }
});
