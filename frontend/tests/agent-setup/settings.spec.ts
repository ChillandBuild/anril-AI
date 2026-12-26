import type { Page } from "@playwright/test";
import { calls, CHAR_NEW, expect, flags, pick, shot, signIn, test } from "./support";

async function openSettings(page: Page) {
  await signIn(page, "admin@e2e.test");
  await page.goto(`/dashboard/agents/characters/${CHAR_NEW}`);
  await page.getByRole("tab", { name: "AI & Memory Settings" }).click();
  await expect(page.getByRole("button", { name: "Save AI settings" })).toBeVisible();
}
const history = (page: Page) => page.getByRole("region", { name: "Settings history" });
const entry = (page: Page, v: number) => history(page).locator(`li[data-entry="${v}"]`);
const reply = (page: Page) => page.locator("#agent-reply-model");
const restores = async (page: Page) => (await calls(page)).filter((c) => c.method === "POST" && c.path.endsWith("/restore"));

test("settings history: list, reason, cancel, restore @mobile", async ({ page }, info) => {
  await openSettings(page);
  await expect(entry(page, 3)).toContainText("Live now");
  await expect(entry(page, 2).getByRole("button", { name: "Restore this configuration" })).toBeDisabled();
  await expect(entry(page, 2)).toContainText("Claude Sonnet 5.5 is not turned on for your business.");
  await shot(page, info, "history", entry(page, 2));

  const restore = entry(page, 1).getByRole("button", { name: "Restore this configuration" });
  const dialog = page.getByRole("dialog");
  await restore.click();
  await expect(dialog.getByRole("button", { name: "Confirm and restore" })).toBeVisible();
  await shot(page, info, "restore-dialog");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toBeHidden();
  expect(await restores(page)).toHaveLength(0);
  await expect(reply(page)).toContainText("Gemini 3.1 Flash Lite");

  await restore.click();
  await dialog.getByRole("button", { name: "Confirm and restore" }).dblclick();
  await expect(dialog).toBeHidden();
  await expect(history(page).getByText("Restored. Version 4 is live now.")).toBeVisible();
  await expect(entry(page, 4)).toContainText("Live now");
  expect(await restores(page)).toHaveLength(1);
  // The panel above follows without a page refresh.
  await expect(reply(page)).toContainText("Gemini 3.8 Flash");
  await shot(page, info, "history-restored-panel", reply(page));
  await shot(page, info, "history-restored", entry(page, 4));
});

test("a normal save keeps its message and adds a version @mobile", async ({ page }, info) => {
  await openSettings(page);
  await expect(entry(page, 3)).toBeVisible();
  await pick(page, "agent-reply-model", "Gemini 3.8 Flash");
  await page.getByRole("button", { name: "Save AI settings" }).click();
  const saved = page.getByText("AI & memory settings saved (v4).");
  await expect(saved).toBeVisible();
  await expect(entry(page, 4)).toContainText("Live now");
  await page.waitForTimeout(3000);
  await expect(saved).toBeVisible();
  await shot(page, info, "settings-saved", saved);
});

test("a colleague's change shows after Reload latest @mobile", async ({ page, problems }, info) => {
  problems.allow(`status of 409 (Conflict)`);
  await openSettings(page);
  await flags(page, { changedElsewhere: true });
  await pick(page, "agent-reply-model", "GPT-6 Luna Standard");
  await page.getByRole("button", { name: "Save AI settings" }).click();
  const conflict = page.getByRole("alert").filter({ hasText: "Settings changed in another tab" });
  await expect(conflict).toBeVisible();
  await shot(page, info, "settings-conflict", conflict);
  await page.getByRole("button", { name: "Reload latest" }).click();
  await expect(reply(page)).toContainText("Gemini 3.8 Flash");
  await expect(conflict).toBeHidden();
  await shot(page, info, "settings-reloaded", reply(page));
});

test("after Reload latest the history also shows the colleague's version", async ({ page, problems }, info) => {
  problems.allow(`status of 409 (Conflict)`);
  await openSettings(page);
  await expect(entry(page, 3)).toBeVisible();
  await flags(page, { changedElsewhere: true });
  await pick(page, "agent-reply-model", "GPT-6 Luna Standard");
  await page.getByRole("button", { name: "Save AI settings" }).click();
  await page.getByRole("button", { name: "Reload latest" }).click();
  await expect(reply(page)).toContainText("Gemini 3.8 Flash");
  await shot(page, info, "history-after-reload", entry(page, 3));
  await expect(entry(page, 4)).toContainText("Arun Kumar");
});
