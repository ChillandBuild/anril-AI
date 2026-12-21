import { afterEach, describe, expect, it, vi } from "vitest";
import { all, click as press, find, has, type } from "../testing/dom";
import { asked, open, wrote } from "../testing/kit";
import { nav } from "../testing/mocks";
import CalendarPage from "./page";
import type { CalendarData } from "./types";

vi.mock("@/lib/staffAttendance", () => import("../testing/mocks").then((m) => m.api));
vi.mock("next/navigation", () => import("../testing/mocks").then((m) => m.navigation));
vi.mock("next/link", () => import("../testing/mocks").then((m) => m.link));
vi.mock("@/components/ui/Select", () => import("../testing/mocks").then((m) => m.select));
vi.mock("sonner", () => import("../testing/mocks").then((m) => m.sonner));

const ROOT = "/dashboard/staff-attendance/calendar";

const month = (more: Partial<CalendarData> = {}): CalendarData => ({
  people: [{ value: 3, label: "Asha · North" }, { value: 4, label: "Ravi (left) · South" }],
  staff: 3, month: "2026-12", day: "2026-12-02",
  grid: {
    title: "Asha · December 2026", weekdays: ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], lead: 1,
    cells: [
      { day: "2026-12-01", n: 1, kind: "present", code: "P", title: "Present", flag: false },
      { day: "2026-12-02", n: 2, kind: "late", code: "L", title: "Late", flag: true },
    ],
    legend: [{ kind: "present", label: "Present" }], prev: "2026-11", next: null,
  },
  detail: {
    title: "Wed 2 Dec · details", lines: [{ label: "Status", value: "Late (12 min)", tone: "warn" }],
    marks: [{ id: 9, title: "✅ In 09:12 AM", status: "Late", review: "needs_review", review_text: "Waiting for review",
      map: "https://maps.google.com/?q=1,2", where: "40 m from office", checks: "Office internet ✓", flags: "Far", selfie: true }],
    breaks: [], checks: [{ label: "11:00 AM", value: "Missed", tone: "bad" }], requests: [], note: "",
  },
  ...more,
});

let shown: Awaited<ReturnType<typeof open>> | null = null;
const show = async (opts: Parameters<typeof open>[1]) => {
  nav.pathname = ROOT;
  return (shown = await open(<CalendarPage />, opts));
};
afterEach(async () => {
  await shown?.unmount();
  shown = null;
});

describe("Calendar", () => {
  it("asks for the person, month and day in the address", async () => {
    await show({ address: "staff=3&month=2026-11&day=2026-12-02", answer: month() });
    expect(asked()).toEqual({ office: null, staff: "3", month: "2026-11", day: "2026-12-02" });
  });

  it("opens a tapped day, and a day says its letter and whether it is flagged", async () => {
    const { container } = await show({ address: "staff=3", answer: month({ day: null, detail: null }) });
    expect(container.textContent).toContain("Tap a day to see its details.");
    const second = find(container, "button", "2026-12-02, Late, flagged");
    expect(second.textContent).toContain("L");
    await press(second);
    expect(wrote()).toBe(`${ROOT}?staff=3&day=2026-12-02`);
  });

  it("goes to another month without the picked day, and to another person keeping it", async () => {
    const { container } = await show({ address: "staff=3&day=2026-12-02", answer: month() });
    await press(find(container, "button", "Previous"));
    expect(wrote()).toBe(`${ROOT}?staff=3&month=2026-11`);
    await type(all(container, (e) => e.getAttribute("type") === "month")[0], "2026-10");
    expect(wrote()).toBe(`${ROOT}?staff=3&month=2026-10`);
    await type(find(container, "select", "Person"), "4");
    expect(wrote()).toBe(`${ROOT}?staff=4&month=2026-10`);
  });

  it("can't go past this month", async () => {
    const { container } = await show({ answer: month() });
    expect(find(container, "button", "Next").getAttribute("disabled")).not.toBeNull();
  });

  it("shows the day: its lines, its marks with selfie and map, its surprise checks", async () => {
    const { container } = await show({ answer: month() });
    const text = container.textContent;
    for (const part of ["Late (12 min)", "Waiting for review", "40 m from office", "Why flagged: Far", "Surprise checks", "Missed"]) expect(text).toContain(part);
    expect(has(container, "button", "Open the selfie: Asha · North, ✅ In 09:12 AM")).toBe(true);
    expect(find(container, "a", "Map: ✅ In 09:12 AM").getAttribute("href")).toBe("https://maps.google.com/?q=1,2");
  });

  it("says so when there is nobody yet", async () => {
    const { container } = await show({ answer: { people: [], staff: null, month: "2026-12", day: null, grid: null, detail: null } });
    expect(container.textContent).toContain("No staff yet.");
  });
});
