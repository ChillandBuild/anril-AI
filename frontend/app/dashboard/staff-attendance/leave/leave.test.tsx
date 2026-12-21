import { beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { attendance } from "@/lib/staffAttendance";
import { all, button, choose, click, field, findButton, text as page, type } from "../testing/dom";
import { open, sent } from "../testing/kit";
import { nav } from "../testing/mocks";
import LeavePage from "./page";
import type { LeaveScreen, Waiting } from "./types";

vi.mock("@/lib/staffAttendance", () => import("../testing/mocks").then((m) => m.api));
vi.mock("next/navigation", () => import("../testing/mocks").then((m) => m.navigation));
vi.mock("next/link", () => import("../testing/mocks").then((m) => m.link));
vi.mock("@/components/ui/Select", () => import("../testing/mocks").then((m) => m.select));
vi.mock("sonner", () => import("../testing/mocks").then((m) => m.sonner));

nav.pathname = "/dashboard/staff-attendance/leave";
const api = vi.mocked(attendance);

const leaveItem: Waiting = {
  key: "l:12", id: 12, request: false, staff_id: 7, name: "Ravi", type: "Casual", when: "Mon 12 Jan (1 day)", reason: "Family", balance: "3 of 12 left",
  step: "Your OK, then HR", can_decide: true, approve: "Approve (send to HR)", why_not: "",
};
const requestItem: Waiting = { ...leaveItem, key: "r:5", id: 5, request: true, name: "Meena", type: "Permission", approve: "Approve", step: "" };
const ownItem: Waiting = { ...leaveItem, key: "l:13", id: 13, name: "Priya", can_decide: false, why_not: "Your own: someone else decides" };

function screen(more: Partial<LeaveScreen> = {}): LeaveScreen {
  return {
    pending: [leaveItem, requestItem, ownItem], approve_all: ["l:12", "r:5"],
    tabs: [{ key: "pending", n: 2 }, { key: "approved", n: 1 }, { key: "rejected", n: 0 }, { key: "cancelled", n: 0 }, { key: "all", n: null }],
    status: "pending", staff: null,
    leaves: [{ id: 20, staff_id: 7, name: "Ravi", type: "Sick", dates: "3 Dec", days: 1, reason: "", status: "approved", from: "WhatsApp", decided: "by Priya (HR)",
      can_decide: false, can_cancel: true }],
    requests: [{ id: 5, staff_id: 8, name: "Meena", kind: "Permission", when: "Tue 13 Jan 10:00–11:00", reason: "Bank", status: "pending", decided: "" }],
    people: [{ value: 7, label: "Ravi", can_add: true }, { value: 9, label: "Priya", can_add: false }],
    types: ["Casual", "Sick"],
    balances: { year: "2026", types: ["Casual"], rows: [{ id: 7, name: "Ravi", left: [3], unpaid: 0 }] },
    leave_types: [{ id: 1, name: "Casual", comp_off: false, per_year: 12, carry_max: 0, paid: true, active: true }],
    holidays: [{ day: "2027-01-14", name: "Pongal", label: "Thu 14 Jan 2027" }],
    ...more,
  };
}

const show = (data: LeaveScreen) => open(<LeavePage />, { answer: data, can: ["view", "leave"] });
const { replace } = nav;

beforeEach(() => {
  vi.clearAllMocks();
  nav.query = "";
  api.act.mockResolvedValue({ ok: true });
});

describe("Leave & requests", () => {
  it("asks with the filters of the address, and puts a picked person there", async () => {
    nav.query = "status=approved&staff=7";
    await show(screen({ status: "approved", staff: 7 }));
    expect(api.page).toHaveBeenCalledWith("leave", { office: null, status: "approved", staff: "7" });
    expect(all("a").map((a) => a.attributes.href)).toContain("/dashboard/staff-attendance/leave?status=rejected&staff=7");
    await type(field("Person"), "");
    expect(replace).toHaveBeenCalledWith("/dashboard/staff-attendance/leave?status=approved", { scroll: false });
  });

  it("approves a leave and a request with their own action, and rejects only after asking", async () => {
    await show(screen());
    await click(button("Approve (send to HR): Ravi, Casual, Mon 12 Jan (1 day)"));
    await click(button("Approve: Meena, Permission, Mon 12 Jan (1 day)"));
    await click(button("Reject: Meena, Permission, Mon 12 Jan (1 day)"));
    expect(sent("request-decide")).toEqual([{ id: 5, d: "approved" }]);
    await click(button("Reject"));
    expect(sent("leave-decide")).toEqual([{ id: 12, d: "approved" }]);
    expect(sent("request-decide")).toEqual([{ id: 5, d: "approved" }, { id: 5, d: "rejected" }]);
  });

  it("loads again when an answer is refused (someone else was faster)", async () => {
    api.act.mockRejectedValue(new Error("This leave was already decided."));
    await show(screen());
    await click(button("Approve: Meena, Permission, Mon 12 Jan (1 day)"));
    expect(toast.error).toHaveBeenCalledWith("This leave was already decided.");
    expect(api.page).toHaveBeenCalledTimes(2);
  });

  it("shows why an item can't be answered, and approves all only after asking", async () => {
    await show(screen());
    expect(page()).toContain("Your own: someone else decides");
    await click(button("Approve all (2)"));
    expect(sent("approve-all")).toEqual([]);
    await click(button("Approve all"));
    expect(sent("approve-all")).toEqual([{ items: "l:12,r:5" }]);
  });

  it("has no Approve all when nothing may be approved", async () => {
    await show(screen({ pending: [ownItem], approve_all: [] }));
    expect(findButton("Approve all (0)")).toBeNull();
    expect(page()).not.toContain("Approve all");
  });

  it("cancels a leave only with a reason, and keeps the reason when it is refused", async () => {
    api.act.mockRejectedValue(new Error("This leave was already decided."));
    await show(screen());
    await click(button("Cancel leave: Ravi, 3 Dec"));
    expect(field("Why is it cancelled?").attributes.minLength).toBe("3");
    await type(field("Why is it cancelled?"), "Came to work");
    await click(button("Cancel leave"));
    expect(sent("leave-cancel")).toEqual([{ id: 20, reason: "Came to work" }]);
    expect(field("Why is it cancelled?").value).toBe("Came to work");
    expect(toast.error).toHaveBeenCalledWith("This leave was already decided.");
  });

  it("adds leave for a person it may be added for, with a half day on one day", async () => {
    await show(screen());
    await click(button("Add leave"));
    expect(all("option").map((o) => o.textContent)).not.toContain("Priya");
    await type(field("Person"), "7");
    await type(field("Type"), "Sick");
    await type(field("From"), "2027-01-05");
    await choose("Half day", "Second half off");
    await type(field("Reason (optional)"), "Doctor");
    await click(button("Add leave"));
    expect(sent("leave-add")).toEqual([{ staff_id: "7", type: "Sick", from_day: "2027-01-05", to_day: "2027-01-05", half: "second", reason: "Doctor" }]);
    expect(findButton("Close")).toBeNull();
  });

  it("changes a leave type and adds a holiday, then clears the holiday form", async () => {
    await show(screen());
    await click(button("Edit Casual"));
    await type(field("Days a year"), "10");
    await choose("Pay", "Loss of pay");
    await click(button("Save"));
    expect(sent("leave-type")).toEqual([{ id: 1, name: "Casual", kind: "leave", per_year: "10", carry_max: "0", paid: "0", active: "1" }]);
    await type(field("Day"), "2027-01-26");
    await type(field("Name"), "Republic Day");
    await click(button("Add holiday"));
    expect(sent("holiday-add")).toEqual([{ day: "2027-01-26", name: "Republic Day" }]);
    expect(field("Name").value).toBe("");
    await click(button("Delete Pongal, Thu 14 Jan 2027"));
    await click(button("Delete"));
    expect(sent("holiday-delete")).toEqual([{ day: "2027-01-14" }]);
  });

  it("hides leave types and holidays without the right, and says when lists are empty", async () => {
    await show(screen({ pending: [], approve_all: [], leaves: [], requests: [], leave_types: null, holidays: null }));
    expect(page()).toContain("Nothing is waiting.");
    expect(page()).toContain("No leave here.");
    expect(page()).not.toContain("Leave types");
    expect(page()).not.toContain("Company holidays");
  });
});
