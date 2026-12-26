import fs from "node:fs";
import path from "node:path";
import type { Page } from "@playwright/test";
import { expect, lab, test } from "../guard";

const DEMO = { tenant: "kelir", run: "demo-kelir-ninai" };
const DATA = path.resolve(__dirname, "../../../lib/memory-lab/data");
const cells = (page: Page, id: string) => page.locator(`[data-row="${id}"]`);
const notesFile = (page: Page) => page.getByLabel("Choose a .json or .csv file");

// The expected numbers below were counted from the raw demo records, not read off the screen.

test("engines: two matched runs show the counted numbers and all eight conversations", async ({ page }) => {
  await page.goto(lab("engines", { ...DEMO, other: "demo-kelir-mem0" }));
  await expect(page.getByText("Too close to call", { exact: false }).first()).toBeVisible();
  await expect(cells(page, "fully_correct")).toContainText("6 of 8");
  await expect(cells(page, "fully_correct")).toContainText("4 of 8");
  await expect(cells(page, "writer_calls")).toContainText(/10.*20/);
  await expect(cells(page, "embedding_calls")).toContainText(/14.*16/);
  await expect(cells(page, "precision")).toContainText("Not evaluated");
  await page.getByRole("group", { name: "Filter by outcome" }).getByRole("button", { name: /Only A correct/ }).click();
  await expect(page.getByRole("button", { name: /Exam next Friday/ })).toBeVisible();
  await expect(page.getByRole("button", { name: /Moved from Chennai/ })).toHaveCount(0);
});

test("engines: different totals name no better side", async ({ page }) => {
  await page.goto(lab("engines", { ...DEMO, other: "demo-kelir-mem0" }));
  await expect(cells(page, "retrieval")).toContainText("Judged on different totals");
  await expect(cells(page, "retrieval")).not.toContainText("Better");
});

test("engines: a real run with no partner is never given a winner", async ({ page }) => {
  await page.goto(lab("engines", { tenant: "astrotamil", run: "r3-verified.single-single" }));
  await expect(page.getByText("No matching run on another engine")).toBeVisible();
  await expect(page.getByText("Better", { exact: true })).toHaveCount(0);
});

test("models: writers and reply models are compared apart", async ({ page }) => {
  await page.goto(lab("models", { ...DEMO, other: "demo-kelir-writer_b" }));
  await expect(cells(page, "extraction")).toContainText("6 of 7");
  await expect(cells(page, "extraction")).toContainText("4 of 6");
  // Judged on 8 and 7 conversations: both costs are shown, neither is called better.
  await expect(cells(page, "cost_per_write")).toContainText("Judged on different totals");
  await expect(cells(page, "cost_per_write")).not.toContainText("Better");
  await page.getByRole("button", { name: "Reply models", exact: true }).click();
  await expect(page.getByText("Reply models on record")).toBeVisible();
});

test("cost: the unresolved bill is named, opens, and is counted once", async ({ page }) => {
  await page.goto(lab("cost", { tenant: "kelir", run: "demo-kelir-blocked" }));
  const money = page.locator("dl").filter({ hasText: "Counted against the budget" });
  for (const usd of ["$0.00067", "$0.00127"]) await expect(money).toContainText(usd); // 0.000674 + 0.0003 + 0.0003
  await page.getByRole("link", { name: /Open the unresolved call/ }).click();
  await expect(page).toHaveURL(/op=/);
  await expect(page.getByRole("button", { name: "Close", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: /release|settle|approve/i })).toHaveCount(0);
});

test("cost: the total matches the records and the filter narrows the list", async ({ page }) => {
  await page.goto(lab("cost", { tenant: "kelir", run: "demo-kelir-mem0" }));
  await expect(page.getByText("$0.00776").first()).toBeVisible();
  const calls = page.locator("tbody tr").filter({ hasText: "demo-kelir-mem0:" });
  await expect(calls).toHaveCount(44);
  await page.getByLabel("Kind").selectOption("reply");
  await expect(calls).toHaveCount(8);
});

test("config: switch engine, save, reload, export and import, never apply", async ({ page }) => {
  await page.goto(lab("config", { tenant: "kelir" }));
  await expect(page.getByRole("button", { name: "Apply to client" })).toBeDisabled();
  await page.getByLabel("Draft name").fill("Mem0 trial");
  await page.getByRole("combobox", { name: "Engine", exact: true }).selectOption("mem0_oss");
  await expect(page.getByLabel("Writer mode")).toHaveCount(0);
  await expect(page.getByLabel("Extraction model")).toBeVisible();
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByText("Saved in this browser.")).toBeVisible();
  await page.reload();
  await expect(page.getByRole("button", { name: /Mem0 trial/ })).toBeVisible();
  await page.getByRole("button", { name: /Mem0 trial/ }).click();
  const waiting = page.waitForEvent("download");
  await page.getByRole("button", { name: "Export", exact: true }).click();
  const file = await (await waiting).path();
  await page.getByLabel("Import a draft file").setInputFiles({ name: "d.json", mimeType: "application/json", buffer: fs.readFileSync(file) });
  await expect(page.getByText("Imported into the form. It is not saved yet.")).toBeVisible();
  await page.getByLabel("Import a draft file").setInputFiles({ name: "bad.json", mimeType: "application/json", buffer: Buffer.from('{"engine":"other"}') });
  await expect(page.getByText("The file was not imported")).toBeVisible();
  // Another client does not see this client's draft.
  await page.goto(lab("config", { tenant: "astrotamil" }));
  await expect(page.getByText("No saved drafts yet.")).toBeVisible();
});

test("evaluations: a broken file is refused, a real one opens, and neither is kept", async ({ page }) => {
  await page.goto(lab("evaluations", DEMO));
  for (const text of ["not json at all", "{}", '{"__proto__":{"a":1}}', "[[["]) {
    await notesFile(page).setInputFiles({ name: "bad.json", mimeType: "application/json", buffer: Buffer.from(text) });
    await expect(page.getByText("The file was not opened")).toBeVisible();
  }
  await notesFile(page).setInputFiles(path.join(DATA, "round3-final-r3.json"));
  await expect(page.getByText("Opened from your computer, not saved")).toBeVisible();
  // This file names its clients, so another client's cases are counted but never shown.
  await notesFile(page).setInputFiles(path.join(DATA, "unified-synthetic-cases.csv"));
  await expect(page.getByText(/cases are hidden because they belong to another client/)).toBeVisible();
  await page.reload();
  await expect(page.getByText("Opened from your computer, not saved")).toHaveCount(0);
});

test("evaluations: markup inside a file is shown as text, never run", async ({ page }) => {
  await page.goto(lab("evaluations", DEMO));
  const [header, row] = fs.readFileSync(path.join(DATA, "unified-synthetic-cases.csv"), "utf8").split(/\r?\n/);
  const evil = "<img src=x onerror=window.__ran=1>";
  await notesFile(page).setInputFiles({ name: "evil.csv", mimeType: "text/csv", buffer: Buffer.from(`${header}\n${row.replace(/^[^,]*/, evil)}\n`) });
  await expect(page.getByText(/Opened from your computer|The file was not opened/)).toBeVisible();
  expect(await page.evaluate(() => (window as unknown as { __ran?: number }).__ran)).toBeUndefined();
  await expect(page.locator('img[src="x"]')).toHaveCount(0);
});

test("evaluations: a review note stays after reload and leaves the grade alone", async ({ page }) => {
  const url = lab("evaluations", { ...DEMO, case: "demo-kelir-ninai:moved-city" });
  await page.goto(url);
  await page.getByRole("radio", { name: "Disagree" }).check();
  await page.getByRole("textbox", { name: "Note" }).fill("ஊர் மாறியது, reply is old");
  await page.getByRole("button", { name: "Save note" }).click();
  await expect(page.getByText(/^Saved .*Disagree/)).toBeVisible();
  await page.reload();
  await expect(page.getByRole("textbox", { name: "Note" })).toHaveValue("ஊர் மாறியது, reply is old");
  await expect(page.getByText("Partly correct").first()).toBeVisible();
  await page.goto(lab("evaluations", { tenant: "astrotamil" }));
  await expect(page.getByText(/0 saved for this client/)).toBeVisible();
});

test("evaluations: filters narrow the list and combine", async ({ page }) => {
  await page.goto(lab("evaluations", DEMO));
  await expect(page.getByText("8 of 8 shown")).toBeVisible();
  await page.getByLabel("Language").selectOption("ta-en");
  await expect(page.getByText("3 of 8 shown")).toBeVisible();
  await page.getByLabel("First failed step").selectOption("retrieval");
  await expect(page.getByText("1 of 8 shown")).toBeVisible();
  await page.getByRole("button", { name: "Clear filters" }).click();
  await expect(page.getByText("8 of 8 shown")).toBeVisible();
});

test("evaluations: playground chats are marked, and none claims to be from the connected API", async ({ page }) => {
  await page.goto(lab("evaluations", { tenant: "kelir", run: "hist-51.anbu_real" }));
  const total = Number((await page.getByText(/^\d+ of \d+ shown$/).innerText()).split(" ")[0]);
  expect(total).toBeGreaterThan(0);
  await expect(page.getByRole("table").getByText("Playground", { exact: true })).toHaveCount(total);
  await page.getByLabel("Chat source").selectOption("connected_api");
  await expect(page.getByText(`0 of ${total} shown`)).toBeVisible();
  await page.getByLabel("Chat source").selectOption("playground");
  await expect(page.getByText(`${total} of ${total} shown`)).toBeVisible();
});

test("health: says nothing is live, filters, and leads to the call", async ({ page }) => {
  await page.goto(lab("health", { tenant: "kelir" }));
  await expect(page.getByText(/No live feed is connected/)).toBeVisible();
  await expect(page.getByText("Not recorded by any source yet")).toHaveCount(7);
  await page.getByLabel("Severity").selectOption("critical");
  await expect(page.getByText(/^2 of 20 shown/)).toBeVisible();
  await page.getByRole("link", { name: "Open the call in Cost" }).first().click();
  await expect(page).toHaveURL(/cost\?.*op=/);
});

test("clients: a run or case of another client is not opened", async ({ page }) => {
  await page.goto(lab("evaluations", { tenant: "astrotamil", run: "demo-kelir-ninai", case: "demo-kelir-ninai:moved-city" }));
  await expect(page.getByText("Moved from Chennai to Bangalore")).toHaveCount(0);
  expect(await page.content()).not.toContain("Velachery");
});
