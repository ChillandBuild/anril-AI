import { defineConfig } from "@playwright/test";
import offline from "./playwright.memory-lab.config";

const api = "http://127.0.0.1:3422";
export default defineConfig({
  ...offline,
  workers: 1,
  testMatch: /live\/.*\.spec\.ts/,
  webServer: {
    command: "node_modules/.bin/next dev -H 127.0.0.1 -p 3417",
    url: "http://127.0.0.1:3417/robots.txt",
    reuseExistingServer: false,
    env: {
      MEMORY_LAB: "developer", MEMORY_LAB_LIVE: "1",
      MEMORY_LAB_LIVE_TENANTS: JSON.stringify({dev:{a:"Example A", b:"Example B", empty:"Empty"}}),
      NEXT_PUBLIC_API_URL: api, NEXT_PUBLIC_SUPABASE_URL: api,
      NEXT_PUBLIC_SUPABASE_ANON_KEY: "offline-no-key", NEXT_TELEMETRY_DISABLED:"1",
    },
  },
});
