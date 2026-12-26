import { afterEach, describe, expect, it, vi } from "vitest";

import { hasMeasuredDiagnostics, settingsScreenOn } from "@/lib/settingsScreen";

// Production keeps the new AI & Memory settings screen off, and its diagnostics column is not there yet:
// panels that only make sense with either stay out of the way until then.
describe("settingsScreenOn", () => {
  afterEach(() => vi.unstubAllEnvs());

  it("is off when the variable is unset", () => {
    vi.stubEnv("NEXT_PUBLIC_RELEASE_B_SETTINGS_UI_ENABLED", "");
    expect(settingsScreenOn()).toBe(false);
  });

  it("is on with 1 or true", () => {
    vi.stubEnv("NEXT_PUBLIC_RELEASE_B_SETTINGS_UI_ENABLED", "true");
    expect(settingsScreenOn()).toBe(true);
    vi.stubEnv("NEXT_PUBLIC_RELEASE_B_SETTINGS_UI_ENABLED", "1");
    expect(settingsScreenOn()).toBe(true);
  });
});

describe("hasMeasuredDiagnostics", () => {
  it("needs at least one measured request", () => {
    expect(hasMeasuredDiagnostics(null)).toBe(false);
    expect(hasMeasuredDiagnostics({ measured_requests: 0 })).toBe(false);
    expect(hasMeasuredDiagnostics({ measured_requests: 4 })).toBe(true);
  });
});
