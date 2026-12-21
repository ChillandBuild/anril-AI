import { beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { attendance } from "@/lib/staffAttendance";
import { button, click, field, findButton, isDisabled, text, type } from "../testing/dom";
import { open as show, sent } from "../testing/kit";
import { nav } from "../testing/mocks";
import SalaryPage from "./page";

vi.mock("@/lib/staffAttendance", () => import("../testing/mocks").then((m) => m.api));
vi.mock("next/navigation", () => import("../testing/mocks").then((m) => m.navigation));
vi.mock("next/link", () => import("../testing/mocks").then((m) => m.link));
vi.mock("@/components/ui/Select", () => import("../testing/mocks").then((m) => m.select));
vi.mock("sonner", () => import("../testing/mocks").then((m) => m.sonner));

nav.pathname = "/dashboard/staff-attendance/salary";
const api = vi.mocked(attendance);
type Answer = Awaited<ReturnType<typeof api.act>>;

function salary(more = {}) {
  return {
    month: "2026-11", month_name: "Nov 2026", max_month: "2026-12", team: "", teams: ["Sales"], title: "Salary for 2026-11 (30 days)",
    note: "Daily rate = monthly salary ÷ days in month", columns: ["Monthly salary", "Not paid (loss of pay) days", "Salary"],
    rows: [{ name: "Ravi", where: "North · Sales", cells: ["₹30,000.00", "1", "₹29,000.00"], not_paid: "absent 1 · unpaid leave 0" }],
    total: { label: "Total (1 person)", cells: ["₹30,000.00", "1", "₹29,000.00"] }, final: null, can_final: true, can_reopen: false,
    estimate: false, phone: "+91 98765 43210", last_month: "2026-11",
    finalised: [{ month: "2026-10", name: "Oct 2026", when: "2026-11-02 10:00 AM", by: "Priya (HR)" }], ...more,
  };
}

const open = (answer = salary()) => show(<SalaryPage />, { answer, can: ["view", "salary"], office: 2 });

beforeEach(() => {
  vi.clearAllMocks();
  nav.query = "";
  api.act.mockResolvedValue({ ok: true } as Answer);
});

describe("Salary", () => {
  it("asks for the month and team of the address, and writes a new team there", async () => {
    nav.query = "month=2026-11&team=Sales";
    await open(salary({ team: "Sales" }));
    expect(api.page).toHaveBeenCalledWith("salary", { office: 2, month: "2026-11", team: "Sales" });
    await type(field("Team"), "");
    expect(nav.replace).toHaveBeenCalledWith("/dashboard/staff-attendance/salary?month=2026-11", { scroll: false });
  });

  it("shows the rows, the total, how it is counted and why days are not paid", async () => {
    await open();
    expect(text()).toContain("Ravi");
    expect(text()).toContain("absent 1 · unpaid leave 0");
    expect(text()).toContain("Total (1 person)");
    expect(text()).toContain("How it is counted: Daily rate = monthly salary ÷ days in month");
  });

  it("marks the month final only after a question", async () => {
    await open();
    await click(button("Mark as final"));
    expect(text()).toContain("Mark Nov 2026 as final?");
    expect(sent("salary-month")).toEqual([]);
    await click(button("Mark as final"));
    expect(sent("salary-month")).toEqual([{ month: "2026-11", do: "final" }]);
  });

  it("opens a final month again after a question", async () => {
    await open(salary({ final: { when: "2026-12-01 09:00 AM", by: "Priya (HR)" }, can_final: false, can_reopen: true }));
    expect(text()).toContain("since 2026-12-01 09:00 AM by Priya (HR)");
    await click(button("Open Oct 2026 again"));
    await click(button("Open again"));
    expect(sent("salary-month")).toEqual([{ month: "2026-10", do: "reopen" }]);
  });

  it("sends the file to my WhatsApp and says where it went", async () => {
    api.act.mockResolvedValue({ ok: true, msg: "Sent to your WhatsApp (+919876543210): Salary-Nov-2026.xlsx" } as Answer);
    await open();
    await click(button("Send to my WhatsApp"));
    expect(sent("salary-send")).toEqual([{ month: "2026-11", team: "" }]);
    expect(toast.success).toHaveBeenCalledWith("Sent to your WhatsApp (+919876543210): Salary-Nov-2026.xlsx");
  });

  it("can't send without a WhatsApp number on this login, and says who adds it", async () => {
    await open(salary({ phone: "" }));
    expect(isDisabled(button("Send to my WhatsApp"))).toBe(true);
    expect(text()).toContain("the owner adds it on the Logins page");
  });

  it("downloads the month for the team as Excel", async () => {
    await open(salary({ team: "Sales" }));
    await click(button("Download Excel"));
    expect(api.download).toHaveBeenCalledWith("excel", { office: 2, type: "salary", month: "2026-11", team: "Sales" });
  });

  it("offers no final button for this month, and says the numbers are so far", async () => {
    await open(salary({ month: "2026-12", month_name: "Dec 2026", can_final: false, estimate: true, finalised: [] }));
    expect(text()).toContain("the numbers are so far (an estimate)");
    expect(findButton("Open again")).toBeNull();
    expect(text()).toContain("No month is final yet.");
  });

  it("says when nobody is in the month", async () => {
    await open(salary({ rows: [], total: null }));
    expect(text()).toContain("Nobody in this month.");
  });

  it("shows the server's text while salary is switched off", async () => {
    await show(<SalaryPage />, { refused: "Salary is switched off (Features).", can: ["view"] });
    expect(text()).toContain("Salary is switched off (Features).");
    expect(findButton("Download Excel")).toBeNull();
  });
});
