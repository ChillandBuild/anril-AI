import { expect, test } from "@playwright/test";

const SKIP_MIDDLEWARE = {
  "x-middleware-subrequest": "middleware:middleware:middleware:middleware:middleware",
};

const LEAKED_DATA_PATTERN =
  /deepseek\/deepseek-v4\.1-flash-1214|openai\/gpt-6-luna|vault:\/\/tenant|sk-live-|SAMPLE_POLICY_FIXTURE|CATALOG_FIXTURE/;

const RELEASE_C_BILLING_PATTERN =
  /wallet balance|top-up credits|monthly subscription invoice|markup margin/i;

test.describe("Release B offline route lockouts & isolation", () => {
  test("customer agent configuration route redirects unauthenticated browsers to /login with no leaked config", async ({
    request,
  }) => {
    for (const path of [
      "/dashboard/agents/characters/agent-1",
      "/dashboard/agents/characters/legacy-1",
    ]) {
      for (const headers of [{}, SKIP_MIDDLEWARE]) {
        const res = await request.get(path, { headers, maxRedirects: 0 });
        expect(res.status()).toBe(307);
        expect(res.headers()["location"] ?? "").toContain("/login");
        const body = await res.text();
        expect(body).not.toMatch(LEAKED_DATA_PATTERN);
        expect(body).not.toMatch(RELEASE_C_BILLING_PATTERN);
      }

      const rscRes = await request.get(path, {
        headers: { RSC: "1" },
        maxRedirects: 0,
      });
      const rscBody = await rscRes.text();
      expect(rscRes.status() === 307 || rscBody.includes("NEXT_REDIRECT")).toBe(true);
      expect(rscBody).not.toMatch(LEAKED_DATA_PATTERN);
      expect(rscBody).not.toMatch(RELEASE_C_BILLING_PATTERN);
    }
  });

  test("operator AI policy route redirects unauthenticated browsers to /operator/login with no leaked policy or credentials", async ({
    request,
  }) => {
    const path = "/operator/client/tenant-demo?tab=ai-policy";
    for (const headers of [{}, SKIP_MIDDLEWARE]) {
      const res = await request.get(path, { headers, maxRedirects: 0 });
      expect(res.status()).toBe(307);
      expect(res.headers()["location"] ?? "").toContain("/operator/login");
      const body = await res.text();
      expect(body).not.toMatch(LEAKED_DATA_PATTERN);
      expect(body).not.toMatch(RELEASE_C_BILLING_PATTERN);
    }

    const rscRes = await request.get(path, {
      headers: { RSC: "1" },
      maxRedirects: 0,
    });
    const rscBody = await rscRes.text();
    expect(rscRes.status() === 307 || rscBody.includes("NEXT_REDIRECT")).toBe(true);
    expect(rscBody).not.toMatch(LEAKED_DATA_PATTERN);
    expect(rscBody).not.toMatch(RELEASE_C_BILLING_PATTERN);
  });

  test("browser navigation to protected Release B routes lands cleanly on login without leaking fixtures or calling external hosts", async ({
    page,
  }) => {
    const externalRequests: string[] = [];
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));
    page.on("request", (req) => {
      const url = req.url();
      if (/^https?:\/\//.test(url) && !/^http:\/\/(127\.0\.0\.1:|localhost:3421\/)/.test(url)) {
        externalRequests.push(url);
      }
    });

    await page.goto("/dashboard/agents/characters/agent-1");
    await expect(page).toHaveURL(/\/login/);
    const customerText = await page.textContent("body");
    expect(customerText ?? "").not.toMatch(LEAKED_DATA_PATTERN);

    await page.goto("/operator/client/tenant-demo?tab=ai-policy");
    await expect(page).toHaveURL(/\/operator\/login/);
    const operatorText = await page.textContent("body");
    expect(operatorText ?? "").not.toMatch(LEAKED_DATA_PATTERN);

    expect(pageErrors).toEqual([]);
    expect(externalRequests).toEqual([]);
  });
});
