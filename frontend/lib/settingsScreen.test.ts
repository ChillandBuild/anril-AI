import { beforeEach, describe, expect, it, vi } from "vitest";
import { getSettingsAccess, hasMeasuredDiagnostics } from "@/lib/settingsScreen";
import { apiFetch } from "@/lib/api";

vi.mock("@/lib/api", () => ({ apiFetch: vi.fn() }));
describe("settings access", () => {
  beforeEach(() => vi.resetAllMocks());
  it("uses authenticated access and only accepts true", async () => {
    vi.mocked(apiFetch).mockResolvedValueOnce({ settings_enabled: true }).mockResolvedValueOnce({ settings_enabled: "true" });
    expect(await getSettingsAccess()).toBe(true);
    expect(apiFetch).toHaveBeenCalledWith("/api/v1/companions/config/access", { cache: "no-store" });
    expect(await getSettingsAccess()).toBe(false);
  });
  it("fails closed when unavailable", async () => {
    vi.mocked(apiFetch).mockRejectedValueOnce(new Error("unavailable"));
    expect(await getSettingsAccess()).toBe(false);
  });
});

describe("hasMeasuredDiagnostics", () => {
  it("needs at least one measured request", () => {
    expect(hasMeasuredDiagnostics(null)).toBe(false);
    expect(hasMeasuredDiagnostics({ measured_requests: 0 })).toBe(false);
    expect(hasMeasuredDiagnostics({ measured_requests: 4 })).toBe(true);
  });
});
