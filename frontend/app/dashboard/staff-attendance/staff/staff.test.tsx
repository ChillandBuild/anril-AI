import { beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { attendance } from "@/lib/staffAttendance";
import { all, button, choose, click, field, findButton, isDisabled, text as page, type } from "../testing/dom";
import { open, sent } from "../testing/kit";
import { nav } from "../testing/mocks";
import StaffPage from "./page";
import type { Person, StaffScreen } from "./types";

vi.mock("@/lib/staffAttendance", () => import("../testing/mocks").then((m) => m.api));
vi.mock("next/navigation", () => import("../testing/mocks").then((m) => m.navigation));
vi.mock("next/link", () => import("../testing/mocks").then((m) => m.link));
vi.mock("@/components/ui/Select", () => import("../testing/mocks").then((m) => m.select));
vi.mock("sonner", () => import("../testing/mocks").then((m) => m.sonner));

nav.pathname = "/dashboard/staff-attendance/staff";
const api = vi.mocked(attendance);

const ravi: Person = {
  id: 7, name: "Ravi", phone: "919876543210", phone_text: "91 98765 43210", level: "Staff", tamil: true,
  consent: { ok: false, text: "Welcome not sent: ask them to say Hi", when: "" }, can_welcome: true, office: "North", team: "Sales", can_team: true,
  shift: "General", shift_label: "09:30–18:30", weekly_off: "Sunday (company rule)", joined_on: "2026-01-05", left_on: "", active: true, can: "remove",
  salary_text: "₹18000",
  edit: { name: "Ravi", phone: "919876543210", branch_id: 3, shift_id: null, team: "Sales", field_staff: false, level: "staff", weekly_off: "default",
    joined_on: "2026-01-05", monthly_salary: 18000 },
};
const meena: Person = { ...ravi, id: 8, name: "Meena", phone: "919800000001", team: "", active: false, can: "add_back", can_welcome: false, salary_text: "" };

function screen(more: Partial<StaffScreen> = {}): StaffScreen {
  return {
    team: "", teams: ["Sales"], can_add: true, can_shifts: true, shows_salary: true, today: "2026-12-22", people: [ravi, meena],
    form: { offices: [{ value: 3, label: "North" }], shifts: [{ value: "", label: "General · 09:30–18:30 (default)" }, { value: 2, label: "Night · 22:00–06:00" }],
      levels: [{ value: "staff", label: "Staff" }, { value: "branch_manager", label: "Branch manager" }], weekly_offs: ["Sun", "none"], company_weekly_off: "Sunday" },
    shifts: [{
      id: 1, name: "General", default: true, flexible: false, times: "09:30–18:30", split: "14:00", split_middle: true, late: "10 min", break: "", weekly_off: "",
      people: 1, can_edit: true, can_default: false, can_remove: false,
      edit: { id: 1, name: "General", kind: "fixed", start_time: "09:30", end_time: "18:30", split_time: "", grace_min: 10, hours_needed: "", window_start: "",
        window_end: "", break_mode: "none", break_min: 0, weekly_off: "" },
    }],
    ...more,
  };
}

const can = ["view", "staff_add", "staff_edit", "roster"];
const show = (data: StaffScreen, rights = can) => open(<StaffPage />, { answer: data, can: rights });
const { replace } = nav;

beforeEach(() => {
  vi.clearAllMocks();
  nav.query = "";
  api.act.mockResolvedValue({ ok: true });
});

describe("Staff & shifts", () => {
  it("asks for the team in the address, and puts a picked team there", async () => {
    nav.query = "team=Sales";
    await show(screen({ team: "Sales" }));
    expect(api.page).toHaveBeenCalledWith("staff", { office: null, team: "Sales" });
    await type(field("Team"), "");
    expect(replace).toHaveBeenCalledWith("/dashboard/staff-attendance/staff", { scroll: false });
  });

  it("searches in the browser by name or number", async () => {
    await show(screen());
    await type(field("Search staff"), "98000");
    expect(page()).toContain("Meena");
    expect(page()).not.toContain("Ravi");
  });

  it("adds a person with exactly the fields of staff-add, and closes after the save", async () => {
    api.act.mockResolvedValue({ ok: true, welcome: "failed" });
    await show(screen());
    await click(button("Add a person"));
    await type(field("Name"), "Chitra");
    await type(field("WhatsApp number"), "98000 00003");
    await type(field("Shift"), "2");
    await choose("Weekly off", "Own days");
    await type(field("Own weekly off"), "Sat, Sun");
    await type(field("Monthly salary ₹"), "21000");
    await click(button("Save"));
    expect(sent("staff-add")).toEqual([{
      name: "Chitra", phone: "98000 00003", branch_id: 3, shift_id: "2", team: "", field_staff: false, level: "staff", weekly_off: "Sat, Sun",
      joined_on: "", monthly_salary: "21000",
    }]);
    expect(findButton("Save")).toBeNull();
    expect(page()).toContain("The welcome could not be sent to Chitra");
  });

  it("keeps what was typed when the server refuses, and sends no salary it may not see", async () => {
    api.act.mockRejectedValue(new Error("Please type a name."));
    await show(screen({ shows_salary: false }));
    await click(button("Edit Ravi"));
    await type(field("Name"), "Ravi Kumar");
    await click(button("Save"));
    expect(sent("staff-add")[0]).not.toHaveProperty("monthly_salary");
    expect(sent("staff-add")[0]).toMatchObject({ name: "Ravi Kumar", phone: "919876543210", weekly_off: "default" });
    expect(field("Name").value).toBe("Ravi Kumar");
    expect(toast.error).toHaveBeenCalledWith("Please type a name.");
    expect(page()).not.toContain("Monthly salary");
  });

  it("removes with a last working day, adds back with a joined date, and sets a team", async () => {
    await show(screen());
    await click(button("Remove Ravi"));
    await type(field("Last working day"), "2026-12-31");
    await click(button("Remove"));
    await click(button("Add back Meena"));
    await click(button("Add back"));
    await click(button("Team of Ravi: Sales"));
    await type(field("Team"), "Support");
    await click(button("Save"));
    expect(sent("staff-active")).toEqual([{ id: 7, on: false, last_day: "2026-12-31" }, { id: 8, on: true, joined_on: "2026-12-22" }]);
    expect(sent("staff-team")).toEqual([{ id: 7, team: "Support" }]);
  });

  it("a branch manager changing an HR-level person: HR is shown picked but can't be picked, and is sent as it was", async () => {
    const hr: Person = { ...ravi, level: "HR", edit: { ...ravi.edit, level: "hr" } };
    await show(screen({ people: [hr] })); // views.staff offers a branch manager no "hr"
    await click(button("Edit Ravi"));
    const levels = all(field("Leave level"), (e) => e.attributes.role === "radio");
    expect(levels.map((e) => [e.textContent, e.attributes["aria-checked"], isDisabled(e)])).toEqual([
      ["Staff", "false", false], ["Branch manager", "false", false], ["HR", "true", true],
    ]);
    await click(button("Save"));
    expect(sent("staff-add")[0]).toMatchObject({ level: "hr" });
  });

  it("a level the login may give is not shown twice", async () => {
    await show(screen({ form: { ...screen().form, levels: [...screen().form.levels, { value: "hr", label: "HR" }] },
      people: [{ ...ravi, level: "HR", edit: { ...ravi.edit, level: "hr" } }] }));
    await click(button("Edit Ravi"));
    const levels = all(field("Leave level"), (e) => e.attributes.role === "radio");
    expect(levels.map((e) => [e.textContent, isDisabled(e)])).toEqual([["Staff", false], ["Branch manager", false], ["HR", false]]);
  });

  it("sends the welcome again and says so", async () => {
    await show(screen());
    await click(button("Send welcome to Ravi"));
    expect(sent("staff-welcome")).toEqual([{ id: 7 }]);
    expect(page()).toContain("Welcome sent to Ravi");
  });

  it("shows no buttons to change people or shifts without the rights", async () => {
    await show(screen({ can_add: false, can_shifts: false, shows_salary: false,
      people: [{ ...ravi, can: "", can_team: false, can_welcome: false }], shifts: screen().shifts.map((s) => ({ ...s, can_edit: false })) }), ["view"]);
    for (const name of ["Add a person", "Edit Ravi", "Remove Ravi", "Send welcome to Ravi", "Add a shift", "Edit General", "Pick the file to check"]) {
      expect(findButton(name)).toBeNull();
    }
    expect(page()).not.toContain("Import staff");
    expect(page()).not.toContain("₹18000");
  });

  it("says so when there is nobody yet", async () => {
    await show(screen({ people: [], teams: [], shifts: [] }));
    expect(page()).toContain("No staff yet.");
    expect(page()).toContain("No shifts yet.");
  });

  it("saves a flexible shift with a marked break, and a fixed one with its split", async () => {
    await show(screen());
    await click(button("Add a shift"));
    await type(field("Name"), "Field");
    await choose("Type", "Flexible hours");
    await type(field("Hours per day"), "8");
    await type(field("Come in from"), "08:00");
    await type(field("Come in until"), "11:00");
    await choose("Break", "Marked by staff");
    await type(field("Break minutes"), "45");
    await click(button("Add shift"));
    expect(sent("shift-save")[0]).toMatchObject({
      id: "", name: "Field", kind: "flexible", hours_needed: "8", window_start: "08:00", window_end: "11:00", break_mode: "marked", break_min: "45", weekly_off: "",
    });
    await click(button("Edit General"));
    await type(field("Half-day split"), "13:30");
    await click(button("Save changes"));
    expect(sent("shift-save")[1]).toMatchObject({ id: 1, kind: "fixed", start_time: "09:30", end_time: "18:30", split_time: "13:30", grace_min: 10 });
  });

  it("makes another shift the default and removes one, after asking", async () => {
    const night = { ...screen().shifts[0], id: 2, name: "Night", default: false, can_default: true, can_remove: true };
    await show(screen({ shifts: [...screen().shifts, night] }));
    await click(button("Make Night the default"));
    await click(button("Make default"));
    await click(button("Remove Night"));
    await click(button("Remove"));
    expect(api.act.mock.calls.map((c) => [c[0], c[1]])).toEqual([["shift-default", { id: 2 }], ["shift-remove", { id: 2 }]]);
  });

  it("checks an Excel file, shows the problem lines first, then adds the good ones", async () => {
    api.upload.mockResolvedValue({
      ok: true, file: "staff.xlsx", rows: [["Name", "Phone"], ["A", "1"], ["B", "9800000005"]],
      people: [
        { line: 3, name: "B", phone: "919800000005", office: "", team: "", shift: "", joined: "", off: "", salary: null, errors: [], again: false },
        { line: 2, name: "A", phone: null, office: "", team: "", shift: "", joined: "", off: "", salary: null, errors: ['Phone "1" looks wrong'], again: false },
      ],
    });
    api.confirmImport.mockResolvedValue({ ok: true, added: 1, skipped: 1 });
    await show(screen());
    const file = new File(["x"], "staff.xlsx");
    await type(field("Pick the file to check"), "", [file]);
    expect(api.upload).toHaveBeenCalledWith("staff", file);
    expect(page().indexOf('Phone "1" looks wrong')).toBeLessThan(page().indexOf("Will be added"));
    await click(button("Add 1 person"));
    expect(api.confirmImport).toHaveBeenCalledWith([["Name", "Phone"], ["A", "1"], ["B", "9800000005"]], "staff.xlsx");
    expect(page()).toContain("Added 1 from the file, 1 not added");
  });
});
