// Who can't get in. Runs the production build three ways and checks that no page shows Memory Lab data.
//   npm run build   (with the dead addresses below), then
//   npx playwright test -c playwright.memory-lab-locked.config.ts
import { defineConfig, devices } from "@playwright/test";

const DEAD = "http://127.0.0.1:9";
const server = (port: number, mode: string) => ({
  command: `npx next start -H 127.0.0.1 -p ${port}`,
  url: `http://127.0.0.1:${port}/robots.txt`,
  timeout: 60_000,
  reuseExistingServer: false,
  env: { MEMORY_LAB: mode, NEXT_TELEMETRY_DISABLED: "1", NEXT_PUBLIC_API_URL: DEAD, NEXT_PUBLIC_SUPABASE_URL: DEAD, NEXT_PUBLIC_SUPABASE_ANON_KEY: "offline-no-key" },
});

export default defineConfig({
  testDir: "./tests/memory-lab",
  testMatch: /locked\/.*\.spec\.ts/,
  fullyParallel: true,
  workers: 3,
  reporter: "list",
  outputDir: "./test-results/memory-lab-locked",
  use: { launchOptions: { executablePath: process.env.MEMORY_LAB_BROWSER || undefined } },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [server(3418, ""), server(3419, "offline"), server(3420, "developer")],
});
