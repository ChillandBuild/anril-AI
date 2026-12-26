// Release B offline browser acceptance checks.
// Starts an isolated Next.js dev server pointed at a dead local API address (no real network or auth bypass).
//   npx playwright test -c playwright.release-b.config.ts
import { defineConfig, devices } from "@playwright/test";

const PORT = 3421;
const DEAD = "http://127.0.0.1:9";

export default defineConfig({
  testDir: "./tests/release-b",
  testMatch: /.*\.spec\.ts/,
  timeout: 60_000,
  retries: 0,
  fullyParallel: true,
  workers: 2,
  reporter: "list",
  outputDir: "./test-results/release-b",
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    screenshot: "only-on-failure",
    launchOptions: { executablePath: process.env.RELEASE_B_BROWSER || undefined },
  },
  projects: [
    { name: "chromium", use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } } },
  ],
  webServer: {
    command: `npx next dev -H 127.0.0.1 -p ${PORT}`,
    url: `http://127.0.0.1:${PORT}/login`,
    timeout: 180_000,
    reuseExistingServer: false,
    env: {
      NEXT_TELEMETRY_DISABLED: "1",
      NEXT_PUBLIC_API_URL: DEAD,
      NEXT_PUBLIC_SUPABASE_URL: DEAD,
      NEXT_PUBLIC_SUPABASE_ANON_KEY: "offline-no-key",
    },
  },
});
