import { expect, shot, signIn, test } from "./support";

test("request feedback persists via API and shows honest status @mobile", async ({ page }, info) => {
  await signIn(page, "admin@e2e.test");
  const savedFeedback: Record<string, { category: string; updated_at: string }> = {};
  await page.route("**/api/v1/companions/requests/feedback*", route => route.fulfill({
    json: { feedback: savedFeedback, storage_pending: false },
  }));
  await page.route("**/api/v1/companions/requests/*/feedback", route => {
    const body = route.request().postDataJSON();
    savedFeedback["1"] = { category: body.category, updated_at: new Date().toISOString() };
    return route.fulfill({ json: { persisted: true, storage_pending: false, category: body.category, updated_at: savedFeedback["1"].updated_at } });
  });
  await page.route("**/api/v1/companions/requests?*", route => route.fulfill({ json: {
    requests: [{
      id: 1, companion_name: "Meera", kind: "chat", external_user_id: "demo", status: 200, ms: 250,
      created_at: new Date().toISOString(),
      diagnostics: {
        version: 1, outcome: "done", stages_ms: { memory_retrieval: 10, prompt_build: 2, reply_generation: 165 },
        memory: { retrieved_count: 2, supplied_count: 1, write_status: "buffered" },
        usage: { calls: 1, calls_with_usage: 1, input_tokens: 41, output_tokens: 28 },
      },
    }], daily: [], total: 1, errors: 0, median_ms: 250, capped: false,
  } }));
  await page.goto("/dashboard/agents/requests");
  const feedback = page.getByLabel("Feedback on this trace");
  await feedback.selectOption("Missing memory");
  await page.getByRole("button", { name: "Save feedback" }).click();
  await expect(page.getByText("Saved across sessions.")).toBeVisible();
  await shot(page, info, "request-trace", feedback);
  await page.reload();
  await expect(feedback).toHaveValue("Missing memory");
});

test("a native fact changes only after confirmation and shows history @mobile", async ({ page }, info) => {
  await signIn(page, "admin@e2e.test");
  const now = new Date().toISOString();
  await page.route("**/api/v1/companions/*/people?*", route => route.fulfill({ json: {
    people: [{ external_user_id: "demo", display_name: "Arun", message_count: 3, last_seen_at: now, fact_count: 1 }], total: 1,
  } }));
  let text = "Lives in Salem";
  await page.route("**/api/v1/companions/*/people/demo/memory**", async route => {
    if (route.request().method() === "PATCH") {
      expect(route.request().postDataJSON()).toEqual({ expected_text: text, text: "Lives in Madurai" });
      text = "Lives in Madurai";
      return route.fulfill({ json: { text } });
    }
    if (route.request().url().includes("/history")) {
      return route.fulfill({ json: { changes: [{ event: "UPDATE", at: now, old_memory: "Lives in Salem", new_memory: "Lives in Madurai", actor_id: "owner_edit", role: null }] } });
    }
    return route.fulfill({ json: { engine: "mem0_oss", memory_scope: "character",
      facts: [{ id: "fact1", section: "life", text, status: "active", learned_by: "Meera", valid_from: null }] } });
  });
  await page.goto("/dashboard/agents/memories");
  await page.getByRole("button", { name: /3 msgs/ }).click();
  await page.getByLabel("Edit fact: Lives in Salem").click();
  await page.getByLabel("Corrected fact").fill("Lives in Madurai");
  await page.getByRole("button", { name: "Review correction" }).click();
  expect(text).toBe("Lives in Salem");
  await page.getByRole("button", { name: "Confirm correction" }).click();
  await page.getByLabel("History for fact: Lives in Madurai").click();
  await expect(page.getByText("Updated", { exact: true })).toBeVisible();
  await expect(page.getByText("Source: owner_edit")).toBeVisible();
  await shot(page, info, "fact-history", page.getByText("Updated", { exact: true }));
});
