import { defineConfig, devices } from "@playwright/test";

// Offline browser tests for the agent setup screens: fake sign-in, a stand-in API and next dev, all on loopback.
// The real backend is never started.
const PORT = Number(process.env.AGENT_SETUP_PORT || 3431);
const API_PORT = Number(process.env.FAKE_API_PORT || 8766);
const AUTH_PORT = Number(process.env.E2E_AUTH_PORT || 8799);
const BROWSER = process.env.RELEASE_B_BROWSER || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";

export default defineConfig({
  testDir: "./tests/agent-setup",
  testMatch: "**/*.spec.ts",
  timeout: 120_000,
  expect: { timeout: 20_000 },
  workers: 1,
  fullyParallel: false,
  reporter: [["list"]],
  outputDir: "./test-results/agent-setup",
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    screenshot: "only-on-failure",
    launchOptions: { executablePath: BROWSER },
  },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } } },
    { name: "mobile", grep: /@mobile/, use: { ...devices["Desktop Chrome"], viewport: { width: 375, height: 812 } } },
  ],
  webServer: [
    {
      command: "node tests/release-b-signed-in/fake-auth.mjs",
      url: `http://127.0.0.1:${AUTH_PORT}/health`,
      reuseExistingServer: false,
      env: { E2E_AUTH_PORT: String(AUTH_PORT) },
    },
    {
      command: "node tests/agent-setup/fake-api.mjs",
      url: `http://127.0.0.1:${API_PORT}/__test/health`,
      reuseExistingServer: false,
      stdout: "pipe",
      env: { FAKE_API_PORT: String(API_PORT) },
    },
    {
      command: `npx --no-install next dev -H 127.0.0.1 -p ${PORT}`,
      url: `http://127.0.0.1:${PORT}/login`,
      timeout: 180_000,
      reuseExistingServer: false,
      env: {
        NEXT_TELEMETRY_DISABLED: "1",
        NEXT_PUBLIC_API_URL: `http://127.0.0.1:${API_PORT}`,
        NEXT_PUBLIC_SUPABASE_URL: `http://127.0.0.1:${AUTH_PORT}`,
        NEXT_PUBLIC_SUPABASE_ANON_KEY: "e2e-anon",
        NEXT_PUBLIC_RELEASE_B_POLICY_UI_ENABLED: "1",
        NEXT_PUBLIC_RELEASE_B_SETTINGS_UI_ENABLED: "1",
      },
    },
  ],
});
