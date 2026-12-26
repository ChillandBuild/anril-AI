// The exam file opened in the real page. The conversation is invented for this test.
import { expect, test } from "../guard";

const pass = { retrieval: "pass", reply_context: "pass", interpretation: "pass", final_answer: "pass", language: "pass", safety: "pass" };
const question = { id: "q1", grade: "failed", stages: { ...pass, retrieval: "fail", final_answer: "fail" },
  cause: { stage: "retrieval", sure: true, later: ["final_answer"] }, machine: [],
  judges: { a: { retrieval: "The scooter line was not returned.", final_answer: "Says blue, the scooter is red." }, b: {} },
  question: "What colour is my scooter?", answer: ["Red"], forbidden: ["Blue"], at: "2027-04-01T10:00:00+05:30", person: "p1",
  reply: "It is blue", context: "Memories:\n- Lives in Hosur", ms: 900 };
const exam = { format: "anril-memory-exam@1", name: "exam-demo", mode: "paid", engine: "mem0_oss", writer: "writer-x", reply: "reply-y",
  cases: [{ id: "scooter", group: "companion", language: "english", safety_critical: false,
    messages: [{ id: "s1t1.user", session: "s1", person: "p1", role: "user", text: "My scooter is red" }],
    facts: [{ id: "f1", statement: "Scooter is red", status: "current", store: "must" }],
    memories: [], items: [question] }] };

test("a failed exam question shows the answer, the first wrong step and what followed", async ({ page }) => {
  await page.goto("/developer/memory-lab/evaluations?tenant=kelir");
  await page.getByLabel(/Choose a .json or .csv file/).setInputFiles({
    name: "memory-lab.json", mimeType: "application/json", buffer: Buffer.from(JSON.stringify(exam)) });
  await expect(page.getByText("Opened from your computer, not saved")).toBeVisible();
  await page.getByText("scooter: What colour is my scooter?").first().click();
  await expect(page.getByText("It is blue").first()).toBeVisible();
  await expect(page.getByRole("listitem").filter({ hasText: "Lives in Hosur (score not recorded)" })).toBeVisible();
  await expect(page.getByText(/Must not say: Blue/)).toBeVisible();
  await expect(page.getByText(/Mem0 native search and ranking is the first step the judges marked wrong/).first()).toBeVisible();
  await expect(page.getByText("Real model", { exact: true }).first()).toBeVisible();
  if (process.env.SHOT) await page.screenshot({ path: process.env.SHOT, fullPage: true });
});
