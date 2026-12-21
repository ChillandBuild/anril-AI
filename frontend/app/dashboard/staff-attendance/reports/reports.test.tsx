import { afterEach, describe, expect, it, vi } from "vitest";
import { all, click as press, find, has, settle, type } from "../testing/dom";
import { asked, open, wrote } from "../testing/kit";
import { api, nav } from "../testing/mocks";
import ReportsPage, { type ReportsData } from "./page";

vi.mock("@/lib/staffAttendance", () => import("../testing/mocks").then((m) => m.api));
vi.mock("next/navigation", () => import("../testing/mocks").then((m) => m.navigation));
vi.mock("next/link", () => import("../testing/mocks").then((m) => m.link));
vi.mock("@/components/ui/Select", () => import("../testing/mocks").then((m) => m.select));
vi.mock("sonner", () => import("../testing/mocks").then((m) => m.sonner));

const ROOT = "/dashboard/staff-attendance";
const numbers = { work: 20, present: 18, late: 3, absent: 1, leave: 1, unpaid: 0.5, off: 4, holidays: 1, hours: "160.00", overtime: "2.50", short: 0, flagged: 1 };

const report = (more: Partial<ReportsData> = {}): ReportsData => ({
  from: "2026-12-01", to: "2026-12-22", branch: null, team: "", overtime: true,
  offices: [{ value: 1, label: "North" }, { value: 2, label: "South" }], teams: ["Sales"],
  people: [{ id: 3, name: "Asha", left: false, where: "North · Sales", ...numbers }],
  late: [{ id: 3, name: "Asha", late: 3, percent: 100 }],
  weekly: { title: "Mon 2026-12-14 to 2026-12-20", text: "Late 3+ times: Asha (3)" },
  files: [{ value: "monthly", label: "Monthly attendance summary" }, { value: "log", label: "Change log" }],
  salary_month: "2026-12", print_month: "2026-12", ...more,
});

let shown: Awaited<ReturnType<typeof open>> | null = null;
const show = async (opts: Parameters<typeof open>[1]) => {
  nav.pathname = `${ROOT}/reports`;
  return (shown = await open(<ReportsPage />, opts));
};
afterEach(async () => {
  await shown?.unmount();
  shown = null;
});

describe("Reports", () => {
  it("asks for the days, office and team in the address", async () => {
    await show({ address: "from=2026-11-01&to=2026-11-30&branch=2&team=Sales", answer: report() });
    expect(asked()).toEqual({ office: null, from: "2026-11-01", to: "2026-11-30", branch: "2", team: "Sales" });
  });

  it("puts the picked days and office into the address; All offices is sent as all", async () => {
    const { container } = await show({ answer: report({ branch: 2 }) });
    const [from, to] = all(container, (e) => e.getAttribute("type") === "date");
    await type(from, "2026-11-01");
    await type(to, "2026-11-30");
    expect(wrote()).toBe(`${ROOT}/reports?from=2026-11-01&to=2026-11-30`);
    await type(find(container, "select", "Office of this report"), "all");
    expect(wrote()).toBe(`${ROOT}/reports?from=2026-11-01&to=2026-11-30&branch=all`);
    await settle();
    expect(asked()).toEqual({ office: null, from: "2026-11-01", to: "2026-11-30", branch: "all", team: "" });
  });

  it("downloads each file for the dates, office and team shown, and the salary file for its month", async () => {
    const { container } = await show({ answer: report({ branch: 2, team: "Sales" }) });
    await press(find(container, "button", "Monthly attendance summary"));
    expect(api.attendance.download).toHaveBeenLastCalledWith("excel",
      { office: 2, type: "monthly", from: "2026-12-01", to: "2026-12-22", team: "Sales" });
    await press(find(container, "button", "Salary 2026-12"));
    expect(api.attendance.download).toHaveBeenLastCalledWith("excel", { office: 2, type: "salary", month: "2026-12", team: "Sales" });
  });

  it("offers no salary file when it is not allowed, and no downloads without the right", async () => {
    const { container } = await show({ answer: report({ salary_month: null, files: [] }) });
    expect(has(container, "button", /Salary/)).toBe(false);
    expect(container.textContent).not.toContain("Downloads");
  });

  it("links to the printable month: everyone, a page per person, one person", async () => {
    const { container } = await show({ answer: report({ team: "Sales" }) });
    expect(find(container, "a", "Print 2026-12").getAttribute("href")).toBe(`${ROOT}/print?month=2026-12&branch=all&team=Sales`);
    expect(find(container, "a", "With a page per person").getAttribute("href")).toBe(`${ROOT}/print?month=2026-12&branch=all&team=Sales&each=1`);
    expect(find(container, "a", "Print the month of Asha").getAttribute("href")).toBe(`${ROOT}/print?month=2026-12&staff=3`);
  });

  it("shows the totals, the most often late and last week's alert", async () => {
    const { container } = await show({ answer: report() });
    for (const part of ["160.00", "2.50", "Loss of pay (days)", "3 days", "Late 3+ times: Asha (3)"]) expect(container.textContent).toContain(part);
  });

  it("leaves out overtime when it is off, and last week for a branch manager", async () => {
    const { container } = await show({ answer: report({ overtime: false, weekly: null, offices: [] }) });
    expect(container.textContent).not.toContain("Overtime");
    expect(container.textContent).not.toContain("Weekly alert");
    expect(has(container, "select", "Office of this report")).toBe(false);
  });

  it("says so when there is nobody", async () => {
    const { container } = await show({ answer: report({ people: [], late: [], weekly: { title: "x", text: null } }) });
    expect(container.textContent).toContain("Nobody in these days.");
    expect(container.textContent).toContain("Nobody was late in these days.");
    expect(container.textContent).toContain("Nothing for last week yet.");
  });
});
