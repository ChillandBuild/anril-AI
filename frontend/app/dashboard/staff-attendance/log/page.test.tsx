import { beforeEach, describe, expect, it, vi } from "vitest";
import { attendance } from "@/lib/staffAttendance";
import { openScreen } from "../testing/kit";
import LogPage from "./page";

vi.mock("@/lib/staffAttendance", () => import("../testing/mocks").then((m) => m.api));
vi.mock("next/navigation", () => import("../testing/mocks").then((m) => m.navigation));
vi.mock("next/link", () => import("../testing/mocks").then((m) => m.link));
vi.mock("@/components/ui/Select", () => import("../testing/mocks").then((m) => m.select));
vi.mock("sonner", () => import("../testing/mocks").then((m) => m.sonner));

const change = (i: number) => ({
  when: `2026-12-${String(1 + (i % 20)).padStart(2, "0")} 10:0${i % 10} AM`, who: i % 2 ? "Priya (HR)" : "Asha (Owner)",
  what: i === 7 ? "Login removed" : "Setting changed", target: i === 7 ? "Ravi" : "Selfie", old: i % 3 ? "1" : "", new: "0",
});

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(attendance.page).mockResolvedValue({ rows: Array.from({ length: 60 }, (_, i) => change(i)) });
});

describe("Change log", () => {
  it("shows the changes in pages", async () => {
    const s = await openScreen(<LogPage />);
    expect(attendance.page).toHaveBeenCalledWith("log", { office: null });
    expect(s.text()).toContain("Showing 1–25 of 60 changes");
    await s.press("Next ›");
    expect(s.text()).toContain("Showing 26–50 of 60 changes");
  });

  it("searches every column in the browser, words in any order, and goes back to page 1", async () => {
    const s = await openScreen(<LogPage />);
    await s.press("Next ›");
    await s.type("Search", "ravi removed");
    expect(s.text()).toContain("Login removed");
    expect(s.text()).toContain("Showing 1–1 of 1 changes");
    await s.type("Search", "nobody-has-this");
    expect(s.text()).toContain("Nothing found");
    expect(attendance.page).toHaveBeenCalledTimes(1);
  });

  it("says when there are no changes yet", async () => {
    vi.mocked(attendance.page).mockResolvedValue({ rows: [] });
    const s = await openScreen(<LogPage />);
    expect(s.text()).toContain("No changes yet.");
  });
});
