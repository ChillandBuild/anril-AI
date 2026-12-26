import { expect, test, lab } from "../guard";

for (const timezoneId of ["America/Los_Angeles", "Asia/Kolkata"]) {
  test.describe(timezoneId, () => {
    test.use({ timezoneId });
    test("overview renders a stable IST timestamp", async ({ page }) => {
      await page.goto(lab("", {tenant:"kelir",run:"demo-kelir-ninai"}));
      await expect(page.getByText("18/12/2026, 15:30:00 IST", {exact:true})).toBeVisible({timeout:1500});
    });
  });
}

test("offline demo cannot read events", async ({request}) => {
  // Next can stream a 200 shell before the page calls notFound().
  const view = await request.get("/developer/memory-lab/live", {headers:{RSC:"1"}});
  const body = await view.text();
  expect(body).toContain("NEXT_NOT_FOUND");
  expect(body).not.toContain("Read events");
  expect((await request.get("/developer/memory-lab/live/events?tenant_id=a")).status()).toBe(404);
});
