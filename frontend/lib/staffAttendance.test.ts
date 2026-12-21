import { beforeEach, describe, expect, it, vi } from "vitest";

const apiFetchMock = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ apiFetch: apiFetchMock, API_URL: "", errorDetailText: vi.fn(), getAuthHeaders: vi.fn() }));

import { attendance } from "./staffAttendance";

beforeEach(() => {
  apiFetchMock.mockReset();
  apiFetchMock.mockResolvedValue({ ok: true });
});

const waitOf = () => apiFetchMock.mock.lastCall?.[2];

describe("how long a change may take", () => {
  it.each(["approve-all", "salary-send", "roster-save", "roster-copy"])("%s: two minutes (it goes over many people)", async (name) => {
    await attendance.act(name, { week: "2026-12-21" }, 3);
    expect(apiFetchMock).toHaveBeenCalledWith(`/api/v1/staff-attendance/do/${name}?office=3`,
      { method: "POST", body: JSON.stringify({ week: "2026-12-21" }) }, 120_000);
  });

  it("other changes: apiFetch's own wait", async () => {
    await attendance.act("leave-decide", { id: 7 });
    expect(waitOf()).toBeUndefined();
  });

  it("the staff import's confirm: two minutes", async () => {
    await attendance.confirmImport([["Asha", "919800000001"]], "staff.xlsx");
    expect(apiFetchMock).toHaveBeenCalledWith("/api/v1/staff-attendance/import/staff/confirm",
      { method: "POST", body: JSON.stringify({ rows: [["Asha", "919800000001"]], file: "staff.xlsx" }) }, 120_000);
  });
});
