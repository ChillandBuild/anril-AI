import type { Page } from "@playwright/test";
import { CHAR_NEW, calls, expect, flags, isMobile, liveSetups, pick, shot, signIn, test } from "./support";

const ADMIN = "admin@e2e.test";
const TESTING_ONLY = "Testing only. Your live agent is unchanged.";
const setupWrites = async (page: Page) => (await calls(page)).filter((c) => c.method !== "GET");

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

test("playground, one setup @mobile", async ({ page }, info) => {
  await openOtherModels(page);
  const liveBefore = (await liveSetups(page))[CHAR_NEW];
  for (const id of ["test-s-engine", "test-s-writer", "test-s-reply"]) await expect(page.locator(`#${id}`)).toContainText("Not chosen");
  await expect(page.getByRole("button", { name: "See the cost" })).toBeDisabled();
  await shot(page, info, "single-empty", page.locator("#test-s-engine"));

  await page.getByRole("button", { name: "Copy live settings" }).click();
  await expect(page.locator("#test-s-reply")).toContainText("Gemini 3.1 Flash Lite");
  await pick(page, "test-s-reply", "Gemini 3.8 Flash");
  await expect(page.locator("#test-s-writer")).toContainText("GPT-6 Luna Standard");
  await expect(page.getByText(TESTING_ONLY, { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "See the cost" }).click();

  const before = page.getByRole("region", { name: "Before you start" });
  await expect(before).toContainText(/Estimated cost per message: \$0\.\d+/);
  await expect(before).toContainText("This test starts with no memories.");
  await expect(before).toContainText("Nothing has been sent yet.");
  expect((await setupWrites(page)).filter((c) => c.path.endsWith("/chat"))).toHaveLength(0);
  await shot(page, info, "single-cost", before);
  await before.getByRole("button", { name: "Start testing" }).click();

  await flags(page, { delaySaves: true });
  await send(page, "What is a fraction?");
  const answers = page.getByRole("region", { name: "Test answers", exact: true });
  await expect(answers).toContainText("here is a short answer from Gemini 3.8 Flash");
  const activity = page.getByRole("region", { name: "Activity: Test answers" });
  await expect(activity).toContainText("Saves waiting: 1");
  await expect(activity).toContainText("Saves done: 1", { timeout: 30_000 });
  await expect(activity).toContainText("Saves waiting: 0");

  await send(page, "Give me one example");
  await expect(answers).toContainText('About "Give me one example"');
  await expect(activity).toContainText("Saves done: 2", { timeout: 30_000 });
  await expect(answers).toContainText("Reply: Gemini 3.8 Flash");
  await expect(answers).toContainText("Reply time 1.2 s");
  await answers.getByText("Memories supplied (1)").click();
  await expect(answers).toContainText("Said: What is a fraction?");
  await activity.getByText("Memories saved so far (2)").click();
  await expect(activity).not.toContainText("Not known");
  await expect(activity).toContainText(/This setup: \$0\.0\d+/);
  await expect(page.getByText(TESTING_ONLY)).toBeVisible();
  await shot(page, info, "single-test", answers);

  await page.getByRole("button", { name: "New chat" }).click();
  await expect(answers).toContainText("No messages yet.");
  if (isMobile(info)) await shot(page, info, "single-activity", activity);
  await page.getByRole("button", { name: "Start over" }).click();
  const confirm = page.getByRole("alertdialog", { name: "Start over?" });
  await expect(confirm).toContainText("Live data is not touched.");
  await shot(page, info, "start-over-confirm", confirm);
  await confirm.getByRole("button", { name: "Cancel" }).click();
  await expect(confirm).toBeHidden();
  expect((await setupWrites(page)).filter((c) => c.path.endsWith("/reset"))).toHaveLength(0);
  await page.getByRole("button", { name: "Start over" }).click();
  await confirm.getByRole("button", { name: "Yes, start over" }).click();
  await expect.poll(async () => (await setupWrites(page)).filter((c) => c.path.endsWith("/reset")).length).toBe(1);

  const writes = await setupWrites(page);
  expect(writes.length).toBeGreaterThan(0);
  for (const c of writes) expect(c.path, "a write outside the test setups").toContain("/playground-setups");
  expect((await liveSetups(page))[CHAR_NEW]).toEqual(liveBefore);
});

test("an unknown cost makes the totals Not known, never a smaller number @mobile", async ({ page }, info) => {
  await openOtherModels(page);
  await page.getByRole("button", { name: "Copy live settings" }).click();
  await pick(page, "test-s-reply", "Gemini 3.8 Flash");
  await page.getByRole("button", { name: "See the cost" }).click();
  await page.getByRole("button", { name: "Start testing" }).click();
  await flags(page, { unknownCost: true });
  await send(page, "What is a fraction?");
  const activity = page.getByRole("region", { name: "Activity: Test answers" });
  await expect(activity).toContainText("Saves done: 1", { timeout: 30_000 });
  await expect(activity.getByText(/^This setup:/)).toHaveText("This setup: Not known");
  await expect(activity.getByText(/^All Playground tests/)).toHaveText("All Playground tests of this character: Not known");
  await shot(page, info, "activity-cost-not-known", activity);
});
