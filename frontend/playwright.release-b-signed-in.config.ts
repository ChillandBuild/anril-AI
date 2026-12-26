// Release B signed-in acceptance checks, fully offline: fake auth (loopback), the real backend with an
// in-memory database (backend/tests/e2e_harness), and a Next dev server.
//   npx playwright test -c playwright.release-b-signed-in.config.ts
import path from "node:path";
import { defineConfig, devices } from "@playwright/test";

const PORT = 3422;
const API = "http://127.0.0.1:8765";
const AUTH = "http://127.0.0.1:8799";
// This worktree's own backend venv; E2E_PYTHON overrides.
const PYTHON = process.env.E2E_PYTHON || path.resolve(__dirname, "../backend/.venv/bin/python");

export default defineConfig({
  testDir: "./tests/release-b-signed-in",
  testMatch: /.*\.spec\.ts/,
  timeout: 120_000,
  expect: { timeout: 20_000 },
  retries: 0,
  fullyParallel: false,
  workers: 1,
  reporter: "list",
  outputDir: "./test-results/release-b-signed-in",
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    screenshot: "only-on-failure",
    launchOptions: {
      executablePath: process.env.RELEASE_B_BROWSER || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    },
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } } }],
  webServer: [
    { command: "node tests/release-b-signed-in/fake-auth.mjs", url: `${AUTH}/health`, reuseExistingServer: false, stdout: "pipe" },
    {
      command: `"${PYTHON}" -m tests.e2e_harness.serve`,
      cwd: path.join(__dirname, "../backend"),
      url: `${API}/__e2e/ready`,
      timeout: 180_000,
      reuseExistingServer: false,
      stdout: "pipe",
      env: { PYTHONDONTWRITEBYTECODE: "1" },
    },
    {
      command: `npx --no-install next dev -H 127.0.0.1 -p ${PORT}`,
      url: `http://127.0.0.1:${PORT}/login`,
      timeout: 180_000,
      reuseExistingServer: false,
      env: {
        NEXT_TELEMETRY_DISABLED: "1",
        NEXT_PUBLIC_API_URL: API,
        NEXT_PUBLIC_SUPABASE_URL: AUTH,
        NEXT_PUBLIC_SUPABASE_ANON_KEY: "e2e-anon",
        NEXT_PUBLIC_RELEASE_B_POLICY_UI_ENABLED: "1",
        NEXT_PUBLIC_RELEASE_B_SETTINGS_UI_ENABLED: "1",
      },
    },
  ],
});
