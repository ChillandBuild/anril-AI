import { expect, lab, test } from "../guard";

const DEMO = { tenant: "kelir", run: "demo-kelir-ninai" };
const MOVED = { ...DEMO, case: "demo-kelir-ninai:moved-city" };

test("overview: a missing measure says so and is never a zero or a pass", async ({ page }) => {
  await page.goto(lab("", { tenant: "astrotamil" }));
  await expect(page.locator('[data-metric="extraction_accuracy"]')).toContainText(/\d+ of \d+/);
  await expect(page.locator('[data-metric="reply_correctness"]')).toContainText("Not evaluated");
});

test("overview: a number opens the conversations behind it", async ({ page }) => {
  await page.goto(lab("", DEMO));
  await page.locator('[data-metric="fully_correct"]').getByRole("button", { name: /did not pass/ }).click();
  await expect(page).toHaveURL(/evaluations\?.*metric=fully_correct/);
});

test("replay: step, jump to the failure, and see memory before and after", async ({ page }) => {
  await page.goto(lab("replay", MOVED));
  await expect(page.getByTestId("position")).toContainText("Message 1 of");
  // Chennai was still current after message 1: the later replacement must not leak into the past.
  await expect(page.getByTestId("memory-panel")).toContainText("Replaced later");
  await expect(page.getByTestId("memory-panel").getByText("Replaced", { exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "Forward" }).click();
  await expect(page.getByTestId("position")).toContainText("Message 2 of");
  await page.getByRole("button", { name: "Go to failure" }).click();
  await expect(page.getByTestId("position")).not.toContainText("Message 2 of");
  await expect(page.getByTestId("memory-panel")).toContainText("Before");
  await expect(page.getByTestId("memory-panel")).toContainText("After");
});

test("replay: a real Tamil case shows its text and admits the missing steps", async ({ page }) => {
  const run = "r3-verified.single-single";
  await page.goto(lab("replay", { tenant: "astrotamil", run, case: `${run}:r3-ta-01` }));
  await expect(page.getByText(/[\u0B80-\u0BFF]{3,}/).first()).toBeVisible();
  await expect(page.getByText(/can't be reconstructed/).first()).toBeVisible();
  await expect(page.getByTestId("final-memory")).toContainText("Missing");
});

test("traces: retrieval is the cause and the wrong reply is its consequence", async ({ page }) => {
  await page.goto(lab("traces", MOVED));
  await expect(page.getByTestId("failure-summary")).toContainText("Retrieval");
  await expect(page.locator('[data-stage="retrieval"]')).toContainText("Cause");
  await expect(page.locator('[data-stage="storage"]')).not.toHaveAttribute("data-status", "failed");
  await expect(page.locator('[data-stage="final_reply"]')).toContainText("Consequence");
  await page.locator('[data-stage="writer"]').click();
  await expect(page.getByTestId("stage-detail")).toContainText("Tokens in");
});

for (const [name, run, scenario, stage] of [
  ["writer", "demo-kelir-mem0", "exam-date", "native_extraction"],
  ["storage", "demo-kelir-writer_b", "food-storage", "storage"],
]) {
  test(`traces: a ${name} failure is named as one`, async ({ page }) => {
    await page.goto(lab("traces", { tenant: "kelir", run, case: `${run}:${scenario}` }));
    await expect(page.locator(`[data-stage="${stage}"]`)).toContainText("Cause");
  });
}

test("inspector: search, history of a replaced memory, and Mem0 fields untouched", async ({ page }) => {
  await page.goto(lab("inspector", { ...MOVED, status: "superseded" }));
  await expect(page.getByTestId("memory-chain").locator("li")).toHaveCount(2);
  await page.goto(lab("inspector", { tenant: "kelir", run: "demo-kelir-mem0" }));
  await expect(page.getByTestId("native-metadata")).toBeVisible();
  await expect(page.getByTestId("memory-detail")).toContainText("Not provided by this engine");
  await page.getByLabel("Search text").fill("zzzz");
  await expect(page.getByText("No memory matches these filters.")).toBeVisible();
});

test("another client's run or conversation never opens", async ({ page }) => {
  await page.goto(lab("replay", { tenant: "astrotamil", run: "demo-kelir-ninai", case: MOVED.case }));
  await expect(page.getByText(/That run does not exist for/)).toBeVisible();
  await expect(page.locator("main")).not.toContainText("Bangalore");
  await page.goto(lab("", { tenant: "no-such-client" }));
  await expect(page.getByText("We can't find that page")).toBeVisible();
  await expect(page.locator("[data-metric]")).toHaveCount(0);
});
