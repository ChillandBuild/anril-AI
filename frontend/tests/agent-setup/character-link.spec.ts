import { CHAR_NEW, CHAR_OLD, expect, signIn, test } from "./support";

test("explicit Playground link overrides a different remembered character @mobile", async ({ page }) => {
  await signIn(page, "admin@e2e.test");
  await page.evaluate(id => sessionStorage.setItem("anril.agents.character", id), CHAR_OLD);
  await page.goto("/dashboard/agents/playground?agent=" + CHAR_NEW);
  await expect(page.getByText("Meera (draft)", {exact: true}).first()).toBeVisible({timeout: 6000});
  await page.goto("/dashboard/agents/playground?agent=unknown");
  await expect(page.getByText(/linked character is unavailable/i)).toBeVisible();
  await expect(page.getByRole("tab", {name:"Try other models"})).toHaveCount(0);
});
