// Memory Lab only. Starts its own offline server on its own port, with every outside address pointed at a dead local one.
//   npx playwright test -c playwright.memory-lab.config.ts
import { defineConfig, devices } from "@playwright/test";

const PORT = 3417;
const DEAD = "http://127.0.0.1:9";

export default defineConfig({
  testDir: "./tests/memory-lab",
  testMatch: /offline\/.*\.spec\.ts/,
  timeout: 60_000,
  retries: 0,
  fullyParallel: true,
  workers: 3,
  reporter: "list",
  outputDir: "./test-results/memory-lab",
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    screenshot: "only-on-failure",
    // An already installed browser, when Playwright's own copy is missing.
    launchOptions: { executablePath: process.env.MEMORY_LAB_BROWSER || undefined },
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } } }],
  webServer: {
    command: `npx next dev -H 127.0.0.1 -p ${PORT}`,
    url: `http://127.0.0.1:${PORT}/developer/memory-lab`,
    timeout: 180_000,
    reuseExistingServer: false,
    env: {
      MEMORY_LAB: "offline",
      NEXT_TELEMETRY_DISABLED: "1",
      NEXT_PUBLIC_API_URL: DEAD,
      NEXT_PUBLIC_SUPABASE_URL: DEAD,
      NEXT_PUBLIC_SUPABASE_ANON_KEY: "offline-no-key",
    },
  },
});
