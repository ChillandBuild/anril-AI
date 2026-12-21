import { afterEach, describe, expect, it, vi } from "vitest";
import { all, click as press, fakeDocument, find, has } from "../testing/dom";
import { asked, open } from "../testing/kit";
import { nav } from "../testing/mocks";
import PrintPage from "./page";
import type { Report } from "./Report";

vi.mock("@/lib/staffAttendance", () => import("../testing/mocks").then((m) => m.api));
vi.mock("next/navigation", () => import("../testing/mocks").then((m) => m.navigation));
vi.mock("next/link", () => import("../testing/mocks").then((m) => m.link));
vi.mock("@/components/ui/Select", () => import("../testing/mocks").then((m) => m.select));
vi.mock("sonner", () => import("../testing/mocks").then((m) => m.sonner));

const ROOT = "/dashboard/staff-attendance";
const numbers = { work: 20, present: 18, late: 3, absent: 1, leave: 1, unpaid: 0, off: 4, holidays: 1, hours: "160.00", overtime: "2.50", short: 0, flagged: 1 };
const row = (id: number, name: string) => ({ id, name, left: false, where: "North", ...numbers });
const asha = { id: 3, name: "Asha", about: "North · Sales · +91 98765 43210", ...numbers, days: [
  { day: "2026-12-01", weekday: "Tue", status: "Late (12 min)", kind: "late", in: "09:12 AM", out: "06:00 PM", hours: "8.30", break: "0.50",
    overtime: "", notes: "Needs review" }] };

const printed = (more: Partial<Report> = {}): Report => ({
  company: "Bloom", month: "2026-12", month_name: "December 2026", so_far: "1 to 22, so far", about: "All offices", made: "2026-12-22 09:02 AM by Priya (HR)",
  overtime: true, summary: { rows: [row(3, "Asha"), row(4, "Ravi")], total: { people: 2, ...numbers, work: 40 } }, people: [], ...more,
});

let shown: Awaited<ReturnType<typeof open>> | null = null;
const show = async (opts: Parameters<typeof open>[1]) => {
  nav.pathname = `${ROOT}/print`;
  return (shown = await open(<PrintPage />, opts));
};
afterEach(async () => {
  await shown?.unmount();
  shown = null;
});

describe("Printable month", () => {
  it("asks for the month, person, office, team and a page per person in the address", async () => {
    await show({ address: "month=2026-11&staff=3&branch=2&team=Sales&each=1", answer: printed() });
    expect(asked()).toEqual({ office: null, month: "2026-11", staff: "3", branch: "2", team: "Sales", each: "1" });
  });

  it("prints with the button and names the PDF after the report", async () => {
    const print = vi.spyOn(globalThis, "print");
    const { container } = await show({ answer: printed() });
    await press(find(container, "button", "Print / Save as PDF"));
    expect(print).toHaveBeenCalled();
    expect(fakeDocument.title).toBe("Bloom · Attendance December 2026 · All offices");
  });

  it("hides Anril's menu and header on paper", async () => {
    const { container } = await show({ answer: printed() });
    const css = all(container, (e) => e.tagName === "STYLE")[0].textContent;
    expect(css).toContain("size: A4");
    expect(css).toContain("body :not(:has(#attendance-report), #attendance-report, #attendance-report *) { display: none !important; }");
    expect(has(container, "article", /Monthly attendance report · December 2026 \(1 to 22, so far\)/)).toBe(true);
  });

  it("adds up everyone, and switches to a page per person", async () => {
    const { container } = await show({ address: "month=2026-12&branch=all&team=Sales", answer: printed() });
    expect(container.textContent).toContain("Total (2 people)");
    expect(find(container, "a", "With a page per person").getAttribute("href")).toBe(`${ROOT}/print?branch=all&team=Sales&month=2026-12&each=1`);
    expect(find(container, "a", "Back to Reports").getAttribute("href")).toBe(`${ROOT}/reports?branch=all&team=Sales&from=2026-12-01&to=2026-12-31`);
  });

  it("shows one person's days, without a summary or a switch", async () => {
    const { container } = await show({ address: "month=2026-12&staff=3", answer: printed({ summary: null, people: [asha] }) });
    for (const part of ["+91 98765 43210", "Late (12 min)", "Needs review", "09:12 AM"]) expect(container.textContent).toContain(part);
    expect(container.textContent).not.toContain("Total (");
    expect(has(container, "a", /page per person|Summary only/)).toBe(false);
  });

  it("leaves out overtime when it is off, and says so when nobody is in the month", async () => {
    const { container } = await show({ answer: printed({ overtime: false, summary: { rows: [], total: null } }) });
    expect(container.textContent).not.toContain("Overtime");
    expect(container.textContent).toContain("Nobody in this month.");
  });

  it("shows why it can't when that person is not one this login may see", async () => {
    const { container } = await show({ address: "staff=99", refused: "Not found" });
    expect(container.textContent).toContain("Not found");
  });
});
