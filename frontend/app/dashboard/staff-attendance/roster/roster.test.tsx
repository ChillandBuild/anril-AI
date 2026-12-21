import { beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { attendance } from "@/lib/staffAttendance";
import { button, click, field, findButton, isDisabled, settle, text, type } from "../testing/dom";
import { open as show, sent } from "../testing/kit";
import { nav } from "../testing/mocks";
import RosterPage from "./page";
import type { RosterPerson } from "./RosterGrid";

vi.mock("@/lib/staffAttendance", () => import("../testing/mocks").then((m) => m.api));
vi.mock("next/navigation", () => import("../testing/mocks").then((m) => m.navigation));
vi.mock("next/link", () => import("../testing/mocks").then((m) => m.link));
vi.mock("@/components/ui/Select", () => import("../testing/mocks").then((m) => m.select));
vi.mock("sonner", () => import("../testing/mocks").then((m) => m.sonner));

nav.pathname = "/dashboard/staff-attendance/roster";
const api = vi.mocked(attendance);
const WEEK = ["2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-25", "2026-12-26", "2026-12-27"];

const person = (id: number, name: string): RosterPerson => ({
  id, name, phone: `9198000000${String(id).padStart(2, "0")}`, branch: "North", team: "Sales",
  cells: WEEK.map((day, i) => ({ day, value: i === 6 ? "off" : "", usual: i === 6 ? "Off" : "General", plan: i === 6 ? "Off" : "General" })),
});

function roster(people = Array.from({ length: 30 }, (_, i) => person(i + 1, `Person ${String(i + 1).padStart(2, "0")}`)), more = {}) {
  return {
    week: WEEK[0], to: WEEK[6], title: "21 Dec 2026 – 27 Dec 2026", last_week: "2026-12-14", next_week: "2026-12-28",
    days: WEEK.map((day) => ({ day, label: day, holiday: day === "2026-12-25" ? "Christmas" : null, off: 0, set: 0 })),
    people, shifts: [{ id: 4, name: "Night", label: "22:00–06:00" }], teams: ["Sales"],
    totals: { people: people.length, of: people.length, set: 0 }, can_set: true, own_branch_only: false, ...more,
  };
}

const open = (answer = roster(), office: number | null = 3) => show(<RosterPage />, { answer, can: ["view", "roster"], office });
const cell = (name: string, day: string) => field(`${name}, ${day}`);

beforeEach(() => {
  vi.clearAllMocks();
  nav.query = "";
  api.act.mockResolvedValue({ ok: true, changed: 2 } as Awaited<ReturnType<typeof api.act>>);
});

describe("Roster", () => {
  it("asks for the week, team and office of the address, and writes a new week there", async () => {
    nav.query = "week=2026-12-23&team=Sales";
    await open();
    expect(api.page).toHaveBeenCalledWith("roster", { office: 3, week: "2026-12-23", team: "Sales" });
    expect(text()).toContain("Holiday: Christmas");
    await click(button("Next week ›"));
    expect(nav.replace).toHaveBeenCalledWith("/dashboard/staff-attendance/roster?week=2026-12-28&team=Sales", { scroll: false });
  });

  it("keeps changes across pages and sends only the changed cells with the week", async () => {
    await open();
    await type(cell("Person 01", WEEK[0]), "4");
    await click(button("Next ›"));
    await type(cell("Person 30", WEEK[6]), "");
    expect(text()).toContain("2 days not saved");
    await click(button("Save the week"));
    // roster.save leaves a person-day alone when its field is not sent, so the other pages keep what is saved
    expect(sent("roster-save")).toEqual([{ week: WEEK[0], [`c_1_${WEEK[0]}`]: "4", [`c_30_${WEEK[6]}`]: "" }]);
    expect(toast.success).toHaveBeenCalledWith("Saved. 2 days changed.");
    expect(text()).toContain("No changes yet");
  });

  it("forgets a change that is put back to what is saved", async () => {
    await open();
    await type(cell("Person 01", WEEK[6]), "4");
    await type(cell("Person 01", WEEK[6]), "off");
    expect(text()).toContain("No changes yet");
    expect(isDisabled(button("Save the week"))).toBe(true);
  });

  it("keeps the changes when the save is refused", async () => {
    api.act.mockRejectedValue(new Error("Shift not found."));
    await open();
    await type(cell("Person 02", WEEK[1]), "off");
    await click(button("Save the week"));
    expect(toast.error).toHaveBeenCalledWith("Shift not found.");
    expect(text()).toContain("1 day not saved");
    expect(cell("Person 02", WEEK[1]).value).toBe("off");
  });

  it("keeps a week's changes when the week changes (its buttons, or the browser's Back), and saves each with its own week", async () => {
    const LAST = ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-19", "2026-12-20"];
    const lastWeek = roster([{ ...person(1, "Person 01"), cells: LAST.map((day) => ({ day, value: "", usual: "General", plan: "General" })) }],
      { week: LAST[0], to: LAST[6], title: "14 Dec 2026 – 20 Dec 2026", days: LAST.map((day) => ({ day, label: day, holiday: null, off: 0, set: 0 })) });
    await open();
    await type(cell("Person 01", WEEK[0]), "4");
    api.page.mockResolvedValue(lastWeek);
    await click(button("‹ Last week"));
    expect(text()).not.toContain("Leave without saving?");
    expect(nav.replace).toHaveBeenCalledWith("/dashboard/staff-attendance/roster?week=2026-12-14", { scroll: false });
    expect(text()).toContain("1 day not saved, in another week");
    expect(cell("Person 01", LAST[0]).value).toBe("");
    await type(cell("Person 01", LAST[2]), "off");
    expect(text()).toContain("2 days not saved, in 2 weeks");

    api.act.mockResolvedValue({ ok: true, changed: 1 } as Awaited<ReturnType<typeof api.act>>);
    await click(button("Save all weeks"));
    expect(sent("roster-save")).toEqual([{ week: WEEK[0], [`c_1_${WEEK[0]}`]: "4" }, { week: LAST[0], [`c_1_${LAST[2]}`]: "off" }]);
    expect(toast.success).toHaveBeenCalledWith("Saved. 2 days changed.");
    expect(text()).toContain("No changes yet");
  });

  it("a refused week stays unsaved with the ones after it; the weeks saved before it are done", async () => {
    await open();
    await type(cell("Person 01", WEEK[0]), "4");
    const NEXT = ["2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-01", "2027-01-02", "2027-01-03"];
    api.page.mockResolvedValue(roster([{ ...person(2, "Person 02"), cells: NEXT.map((day) => ({ day, value: "", usual: "General", plan: "General" })) }],
      { week: NEXT[0], days: NEXT.map((day) => ({ day, label: day, holiday: null, off: 0, set: 0 })) }));
    nav.replace("/dashboard/staff-attendance/roster?week=2026-12-28"); // the browser's Forward: the address changes, nobody asks
    await settle();
    expect(api.page).toHaveBeenLastCalledWith("roster", { office: 3, week: "2026-12-28", team: "" });
    await type(cell("Person 02", NEXT[1]), "off");
    api.act.mockResolvedValueOnce({ ok: true, changed: 1 } as Awaited<ReturnType<typeof api.act>>);
    api.act.mockRejectedValueOnce(new Error("Shift not found."));
    await click(button("Save all weeks"));
    expect(sent("roster-save")).toEqual([{ week: WEEK[0], [`c_1_${WEEK[0]}`]: "4" }, { week: NEXT[0], [`c_2_${NEXT[1]}`]: "off" }]);
    expect(toast.error).toHaveBeenCalledWith("Shift not found.");
    expect(text()).toContain("1 day not saved");
    expect(cell("Person 02", NEXT[1]).value).toBe("off");
  });

  it("copies last week only after a question, and not while changes are unsaved", async () => {
    await open();
    await click(button("Copy last week"));
    expect(sent("roster-copy")).toEqual([]);
    expect(text()).toContain("for all staff of the office picked at the top (not only the ones shown)");
    await click(button("Copy last week")); // the question's own button
    expect(sent("roster-copy")).toEqual([{ week: WEEK[0] }]);
    await type(cell("Person 01", WEEK[0]), "4");
    expect(isDisabled(button("Copy last week"))).toBe(true);
    expect(text()).toContain("Save or undo your changes first.");
  });

  it("uploads the week from Excel for this week and office, and shows what is wrong", async () => {
    api.upload.mockRejectedValueOnce(new Error("Nothing was saved. Please fix: Line 4: no shift called \"Nite\""));
    await open();
    const file = new File(["x"], "roster.xlsx");
    await type(field("Excel (.xlsx) or .csv file"), "", [file]);
    await click(button("Upload"));
    expect(api.upload).toHaveBeenCalledWith("roster", file, { week: WEEK[0], office: 3 });
    expect(text()).toContain("Line 4: no shift called \"Nite\"");
    expect(isDisabled(button("Upload"))).toBe(true); // picked again after fixing it
  });

  it("downloads this week as Excel", async () => {
    await open();
    await click(button("This week as Excel"));
    expect(api.download).toHaveBeenCalledWith("roster-template", { office: 3, week: WEEK[0] });
  });

  it("finds people in the loaded week by name or phone", async () => {
    await open();
    await type(field("Find a person"), "919800000012");
    expect(text()).toContain("Person 12");
    expect(text()).not.toContain("Person 11");
  });

  it("shows the plan without pickers or buttons to a login that can't set it", async () => {
    await open(roster(undefined, { can_set: false }));
    expect(() => cell("Person 01", WEEK[0])).toThrow();
    expect(findButton("Save the week")).toBeNull();
    expect(findButton("Copy last week")).toBeNull();
  });

  it("says when there is nobody", async () => {
    await open(roster([]));
    expect(text()).toContain("No staff yet.");
    expect(findButton("Save the week")).toBeNull();
  });

  it("shows why the week could not be loaded", async () => {
    await show(<RosterPage />, { refused: "You do not have access to this page.", can: ["view"] });
    expect(text()).toContain("You do not have access to this page.");
    expect(findButton("Try again")).not.toBeNull();
  });
});
