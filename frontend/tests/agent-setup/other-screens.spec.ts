import { API, CHAR_NEW, CHAR_OLD, calls, expect, flags, pick, shot, signIn, test } from "./support";
import { operatorSignIn } from "../release-b-signed-in/helpers";

const ADMIN = "admin@e2e.test";

test("new character: nothing picked, refusal next to the picker, then success @mobile", async ({ page, problems }, info) => {
  problems.allow(/status of 422/);
  await signIn(page, ADMIN);
  await page.goto("/dashboard/agents/characters");
  await page.getByRole("button", { name: "New character" }).first().click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("New character");
  for (const id of ["new-memory_engine_id", "new-memory_writer_model_id", "new-reply_model_id"]) {
    await expect(dialog.locator(`#${id}`)).toContainText(/Choose|Not chosen|Pick|Select/);
  }
  const create = dialog.getByRole("button", { name: "Create", exact: true });
  await expect(create).toBeDisabled();
  await shot(page, info, "create-empty");
  await dialog.locator("#new-agent-name").fill("Asha");
  await pick(page, "new-memory_engine_id", "Mem0 Native");
  await pick(page, "new-memory_writer_model_id", "GPT-6 Luna Standard");
  await expect(create).toBeDisabled();
  await pick(page, "new-reply_model_id", "Gemini 3.8 Flash");
  await flags(page, { refuseWriter: true });
  await create.click();
  await expect(dialog.getByText(/not allowed|not turned on|GPT-6 Luna Standard\./i).first()).toBeVisible();
  // The refusal sits next to the writer picker: below it and above the reply picker.
  const [writer, note, replyBox] = await Promise.all([
    dialog.locator("#new-memory_writer_model_id").boundingBox(),
    dialog.getByText("Pick one of these: GPT-6 Luna Standard.").boundingBox(),
    dialog.locator("#new-reply_model_id").boundingBox(),
  ]);
  expect(note!.y).toBeGreaterThanOrEqual(writer!.y + writer!.height);
  expect(note!.y + note!.height).toBeLessThanOrEqual(replyBox!.y);
  await shot(page, info, "create-refused");
  await create.click();
  await page.waitForURL(/\/dashboard\/agents\/characters\/[0-9a-f-]+/);
  await expect(page.getByText("Asha").first()).toBeVisible();
  await shot(page, info, "create-done");
});

test("new character: Escape closes an open list first, then the window", async ({ page, problems }) => {
  problems.allow(/status of 422/);   // the server's "pick these first" is what opens this window
  await signIn(page, ADMIN);
  await page.goto("/dashboard/agents/characters");
  await page.getByRole("button", { name: "New character" }).first().click();
  const dialog = page.getByRole("dialog");
  await dialog.locator("#new-agent-name").fill("Asha");
  await dialog.locator("#new-memory_engine_id").click();
  await expect(page.getByRole("listbox")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("listbox")).toHaveCount(0);
  await expect(dialog.locator("#new-agent-name")).toHaveValue("Asha");
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
});

test("switching character keeps Try other models open while the next one loads", async ({ page, problems }) => {
  problems.allow(/status of 409/);   // the old-memory character says "not applicable"
  const made = await page.request.post(`${API}/api/v1/companions`, {
    data: { name: "Asha", memory_engine_id: "mem0_oss", memory_writer_model_id: "openai/gpt-6-luna", reply_model_id: "google/gemini-3.8-flash" },
  });
  const { id } = await made.json();
  await signIn(page, ADMIN);
  await page.goto("/dashboard/agents/playground");
  const tab = page.getByRole("tab", { name: "Try other models" });
  await tab.click();
  await expect(page.getByRole("button", { name: "Copy live settings" })).toBeVisible();
  let release = () => {};
  const held = new Promise<void>((r) => (release = r));
  await page.route(`**/companions/${id}/playground-setups`, async (route) => {
    await held;
    await route.continue();
  });
  const picker = page.locator("#pg-panel-other").getByRole("combobox", { name: "Character", exact: true });
  await picker.click();
  await page.getByRole("option", { name: /^Asha/ }).click();
  await expect(picker).toContainText("Asha");
  await expect(tab).toHaveAttribute("aria-selected", "true");
  release();
  await expect(page.getByRole("button", { name: "Copy live settings" })).toBeVisible();
  await expect(tab).toHaveAttribute("aria-selected", "true");
});

test("old-memory character: chat only, another model still works @mobile", async ({ page, problems }, info) => {
  problems.allow(/status of 409/);
  await page.addInitScript((id) => window.sessionStorage.setItem("anril.agents.character", id), CHAR_OLD);
  await signIn(page, ADMIN);
  await page.goto("/dashboard/agents/playground");
  const model = page.getByRole("combobox", { name: "Model" }).or(page.getByRole("button", { name: "Model", exact: true }));
  await expect(model).toBeVisible();
  await expect(page.getByRole("tab", { name: "Try other models" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /save|review/i })).toHaveCount(0);
  await model.click();
  await page.getByRole("option", { name: /Gemini 3\.8 Flash/ }).click();
  const box = page.getByRole("textbox").last();
  await box.fill("Hello there");
  await box.press("Enter");
  await expect(page.getByText("Old memory answer.")).toBeVisible();
  await shot(page, info, "old-memory");
  const sent = (await calls(page)).filter((c) => c.method === "POST" && c.path.endsWith("/test-chat"));
  expect(sent).toHaveLength(1);
  expect(sent[0].body.model).toBe("google/gemini-3.8-flash");
});

test("playground switched off: the old Playground, no extra tab @mobile", async ({ page, problems }, info) => {
  problems.allow(/status of 404/);
  await flags(page, { playgroundOff: true });
  await signIn(page, ADMIN);
  await page.goto("/dashboard/agents/playground");
  await expect(page.getByRole("textbox").last()).toBeVisible();
  await expect.poll(async () => (await calls(page)).some((c) => c.path.includes(`${CHAR_NEW}/playground-setups`))).toBe(true);
  await page.waitForTimeout(1500);
  await expect(page.getByRole("tab", { name: "Try other models" })).toHaveCount(0);
  await expect(page.getByRole("tablist", { name: "Playground" })).toHaveCount(0);
  await shot(page, info, "playground-off");
});

test("operator sees the model table", async ({ page, problems }, info) => {
  problems.allow(/409 \(Conflict\).*\/memory\/stuck/);   // no stuck-memory data in the stand-in
  // On a cold dev server the form can be filled before the page is ready, so try until we are past the sign-in page.
  await expect(async () => {
    await operatorSignIn(page, ADMIN);
    await page.waitForURL((url) => url.pathname.startsWith("/operator/") && url.pathname !== "/operator/login", { timeout: 8_000 });
  }).toPass({ timeout: 60_000 });
  await page.goto("/operator/client/aaaaaaaa-0000-4000-8000-000000000001?section=ai-policy");
  const heading = page.getByRole("heading", { name: "Allowed Models Catalogue" });
  await expect(heading).toBeVisible();
  await expect(page.getByRole("checkbox", { name: "Allow Gemini 3.8 Flash as reply model" })).toBeChecked();
  await shot(page, info, "operator-models", heading, true);
});
