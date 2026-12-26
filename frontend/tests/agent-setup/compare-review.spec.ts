import type { Page } from "@playwright/test";
import { CHAR_NEW, calls, expect, flags, liveSetups, pick, shot, signIn, test } from "./support";

const ADMIN = "admin@e2e.test";
const posts = async (page: Page, end: string) => (await calls(page)).filter((c) => c.method === "POST" && c.path.endsWith(end));

async function openOtherModels(page: Page) {
  await signIn(page, ADMIN);
  await page.goto("/dashboard/agents/playground");
  await page.getByRole("tab", { name: "Try other models" }).click();
  await expect(page.getByRole("button", { name: "Copy live settings" })).toBeVisible();
}

async function send(page: Page, text: string) {
  await page.getByLabel("Test message").fill(text);
  await page.getByLabel("Test message").press("Enter");
}

async function startCompare(page: Page, replyB: string) {
  await openOtherModels(page);
  await page.getByRole("button", { name: "Compare A and B" }).click();
  // Each side has its own button.
  for (const side of ["A", "B"]) await page.getByRole("group", { name: `Configuration ${side}` }).getByRole("button", { name: "Copy live settings" }).click();
  await pick(page, "test-a-reply", "Gemini 3.8 Flash");
  await pick(page, "test-b-reply", replyB);
  await page.getByRole("button", { name: "See the cost" }).click();
  await expect(page.getByRole("region", { name: "Before you start" })).toBeVisible();
}

const thread = (page: Page, side: "A" | "B") => page.getByRole("region", { name: `Configuration ${side}`, exact: true });

test("compare A and B, one side fails @mobile", async ({ page }, info) => {
  await startCompare(page, "GPT-6 Luna Standard");
  const before = page.getByRole("region", { name: "Before you start" });
  await expect(before).toContainText("Both setups use your AI budget.");
  await shot(page, info, "compare-cost", before);
  await before.getByRole("button", { name: "Start testing" }).click();
  await flags(page, { failSideB: true });
  await send(page, "What is a fraction?");
  await expect(thread(page, "A")).toContainText("short answer from Gemini 3.8 Flash");
  await expect(thread(page, "B")).toContainText("The model did not answer in time.");
  expect(await posts(page, "/sides/a/chat")).toHaveLength(1);
  expect(await posts(page, "/sides/b/chat")).toHaveLength(1);
  // The timed-out reply is still held, so B and the whole Playground read as not known, never $0.
  const activityB = page.getByRole("region", { name: "Activity: Configuration B", exact: true });
  await expect(activityB).toContainText("This setup: Not known");
  await expect(activityB).toContainText("All Playground tests of this character: Not known");
  await expect(activityB).not.toContainText("$0.00 ");
  await expect(activityB).not.toContainText(/This setup: \$/);
  await shot(page, info, "compare-b-failed", activityB);

  await thread(page, "B").getByRole("button", { name: "Try again" }).click();
  await expect(thread(page, "B")).toContainText("short answer from GPT-6 Luna Standard");
  await expect(thread(page, "A")).toContainText("short answer from Gemini 3.8 Flash");
  expect(await posts(page, "/sides/a/chat")).toHaveLength(1);
  expect(await posts(page, "/sides/b/chat")).toHaveLength(2);
  await shot(page, info, "compare", thread(page, "A"));
});

test("compare: a saved answer that was lost is not asked twice @mobile", async ({ page, problems }) => {
  problems.allow(/net::ERR_EMPTY_RESPONSE|net::ERR_CONNECTION_RESET/);
  await startCompare(page, "GPT-6 Luna Standard");
  await page.getByRole("button", { name: "Start testing" }).click();
  await flags(page, { loseAnswer: true });
  await send(page, "What is a decimal?");
  await expect(thread(page, "A")).toContainText("short answer from Gemini 3.8 Flash");
  await expect(thread(page, "B")).toContainText("short answer from GPT-6 Luna Standard");
  await expect(page.getByRole("button", { name: "Try again" })).toHaveCount(0);
  expect(await posts(page, "/sides/a/chat")).toHaveLength(1);
  expect(await posts(page, "/sides/b/chat")).toHaveLength(1);
});

test("a missing price says Not known, never $0 @mobile", async ({ page }, info) => {
  await startCompare(page, "Claude Sonnet 5.5");
  const before = page.getByRole("region", { name: "Before you start" });
  await expect(before).toContainText("Estimated cost per message: Not known");
  await expect(before).toContainText("Claude Sonnet 5.5, Not known");
  await expect(before).not.toContainText(/\$0(?![.\d])|\$0\.0+(?!\d)/);
  await shot(page, info, "cost-not-known", before);
});

test("review live changes: cancel changes nothing, one apply on a double click @mobile", async ({ page, problems }, info) => {
  problems.allow(`status of 409 (Conflict)`);
  await openOtherModels(page);
  await page.getByRole("button", { name: "Copy live settings" }).click();
  await pick(page, "test-s-reply", "Gemini 3.8 Flash");
  await page.getByRole("button", { name: "See the cost" }).click();
  await page.getByRole("button", { name: "Start testing" }).click();
  const liveBefore = (await liveSetups(page))[CHAR_NEW];
  const open = page.getByRole("button", { name: "Review live changes" });
  const dialog = page.getByRole("dialog");
  const changedRows = async () => {
    if (info.project.name === "desktop") {
      await expect(dialog.locator('tr[data-changed="true"]')).toHaveCount(1);
      await expect(dialog.locator('tr[data-changed="true"]')).toHaveAttribute("data-row", "reply");
    } else await expect(dialog.getByText("Changed", { exact: true }).filter({ visible: true })).toHaveCount(1);
  };

  await open.click();
  await expect(dialog).toContainText("Existing customer memories will be preserved.");
  await changedRows();
  await shot(page, info, "confirm-dialog");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toBeHidden();
  await open.click();
  await expect(dialog).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await open.click();
  await expect(dialog).toBeVisible();
  await page.reload();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  expect(await posts(page, "/config-changes/apply")).toHaveLength(0);
  expect((await liveSetups(page))[CHAR_NEW]).toEqual(liveBefore);

  const tab = page.getByRole("tab", { name: "Try other models" });
  await tab.click();
  await flags(page, { configChangedOnce: true });
  await open.click();
  await dialog.getByRole("button", { name: "Confirm and apply" }).click();
  await expect(dialog).toContainText("Someone changed these settings while you were reviewing.");
  await shot(page, info, "confirm-dialog-changed");
  const first = await posts(page, "/config-changes/apply");
  expect(first).toHaveLength(1);
  await dialog.getByRole("button", { name: "Confirm and apply" }).dblclick();
  await expect(dialog).toBeHidden();
  await expect(page.getByText("Version 5 is live now.")).toBeVisible();
  const sent = await posts(page, "/config-changes/apply");
  expect(sent).toHaveLength(2);
  expect(sent[1].body.base_version).toBe(first[0].body.base_version + 1);
  const liveNow = (await liveSetups(page))[CHAR_NEW];
  expect(liveNow.reply_model_id).toBe("google/gemini-3.8-flash");
  const panel = page.getByRole("region", { name: "Live agent", exact: true });
  await expect(panel).toContainText("Gemini 3.8 Flash");
  await expect(panel).toContainText("5");
  await shot(page, info, "after-apply", panel);
});

test("review from compare: A and B each have their own button @mobile", async ({ page }, info) => {
  await startCompare(page, "GPT-6 Luna Standard");
  await page.getByRole("button", { name: "Start testing" }).click();
  await expect(page.getByRole("button", { name: "Review Configuration A" })).toBeVisible();
  await page.getByRole("button", { name: "Review Configuration B" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("GPT-6 Luna Standard");
  await expect(dialog).not.toContainText("Gemini 3.8 Flash");
  await shot(page, info, "confirm-dialog-ab");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  expect(await posts(page, "/config-changes/apply")).toHaveLength(0);
});

test("a saved change whose answer was lost shows as live after closing the window", async ({ page, problems }) => {
  problems.allow(/net::ERR_EMPTY_RESPONSE|net::ERR_CONNECTION_RESET/);
  await openOtherModels(page);
  await page.getByRole("button", { name: "Copy live settings" }).click();
  await pick(page, "test-s-reply", "Gemini 3.8 Flash");
  await page.getByRole("button", { name: "See the cost" }).click();
  await page.getByRole("button", { name: "Start testing" }).click();
  const panel = page.getByRole("region", { name: "Live agent", exact: true });
  await expect(panel).not.toContainText("Gemini 3.8 Flash");
  await flags(page, { loseApply: true });
  await page.getByRole("button", { name: "Review live changes" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("button", { name: "Confirm and apply" }).click();
  await expect(dialog.getByRole("alert").first()).toBeVisible();
  expect((await liveSetups(page))[CHAR_NEW].reply_model_id).toBe("google/gemini-3.8-flash");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(panel).toContainText("Gemini 3.8 Flash");
});
