// Memory Lab screenshots of real Release B engine traces, fully offline: fake auth (loopback), the real
// backend with an in-memory database and scripted model replies (tests/e2e_harness/serve_memory_lab), and
// a Next dev server in developer mode.
//   npx --no-install playwright test -c playwright.memory-lab-release-b.config.ts
import path from "node:path";
import { defineConfig } from "@playwright/test";
import base from "./playwright.release-b-signed-in.config";
import { TENANT_A } from "./tests/release-b-signed-in/constants.mjs";

const ADMIN_ID = "11111111-0000-4000-8000-000000000001";
const [auth, api, web] = base.webServer as Exclude<typeof base.webServer, undefined | { command: string }>;

export default defineConfig({
  ...base,
  testMatch: /memory-lab\.lab\.ts/,
  outputDir: "./test-results/memory-lab-release-b",
  webServer: [
    auth,
    { ...api, command: api.command.replace("tests.e2e_harness.serve", "tests.e2e_harness.serve_memory_lab"),
      cwd: path.join(__dirname, "../backend") },
    { ...web, env: { ...web.env, MEMORY_LAB: "developer", MEMORY_LAB_LIVE: "1",
      MEMORY_LAB_LIVE_TENANTS: JSON.stringify({ [ADMIN_ID]: { [TENANT_A]: "Business A Traders" } }) } },
  ],
});
