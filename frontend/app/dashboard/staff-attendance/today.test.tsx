import { afterEach, describe, expect, it, vi } from "vitest";
import { all, click as press, fakeDocument, find, has, settle, submit, type } from "./testing/dom";
import { asked, open, wrote } from "./testing/kit";
import { api, sonner } from "./testing/mocks";
import TodayPage from "./page";
import type { Mark, TodayData } from "./today/types";

vi.mock("@/lib/staffAttendance", () => import("./testing/mocks").then((m) => m.api));
vi.mock("next/navigation", () => import("./testing/mocks").then((m) => m.navigation));
vi.mock("next/link", () => import("./testing/mocks").then((m) => m.link));
vi.mock("@/components/ui/Select", () => import("./testing/mocks").then((m) => m.select));
vi.mock("sonner", () => import("./testing/mocks").then((m) => m.sonner));

const mark = (more: Partial<Mark> = {}): Mark => ({
  id: 7, staff_id: 3, selfie: "yes", name: "Asha", office: "North", in: true, time: "09:20 AM", status: "Late",
  map: "https://maps.google.com/?q=1,2", distance: "40 m", gps: "GPS ±12 m", wifi: "Not office", qr: false, flags: "Far from office",
  review: "needs_review", reviewed: "", can_review: true, ...more,
});

const day = (more: Partial<TodayData> = {}): TodayData => ({
  day: "2026-12-22", show: "all", team: "", teams: ["Sales"], overtime: true,
  counts: [{ key: "in", label: "In", n: 4 }, { key: "flags", label: "Flags", n: 1 }],
  waiting: 2, alerts: { total: 1, more: 0, list: [{ staff_id: 3, at: 1, who: "Asha · 09:20 AM check-in", what: "Far from office" }] },
  people: [{ id: 3, name: "Asha", where: "North · Sales", status: "Late", kind: "late", in: "09:20 AM", out: "on shift", hours: "", short: "",
    break: "", long_break: "", overtime: "", shift: "Day · 09:00 AM – 06:00 PM", roster: false, checks: "GPS 40 m" }],
  marks: [mark()], surprise: { on: true, list: [] },
  files: [{ value: "monthly", label: "Monthly" }, { value: "marks", label: "Every mark" }], files_from: "2026-12-01", files_to: "2026-12-22", ...more,
});

let shown: Awaited<ReturnType<typeof open>> | null = null;
const show = async (opts: Parameters<typeof open>[1]) => (shown = await open(<TodayPage />, opts));
afterEach(async () => {
  await shown?.unmount();
  shown = null;
});

describe("Today", () => {
  it("asks for the day, the marks to show and the team in the address", async () => {
    await show({ address: "from=2026-12-01&show=review&team=Sales", answer: day() });
    expect(api.attendance.page).toHaveBeenCalledWith("today", { office: null, from: "2026-12-01", show: "review", team: "Sales" });
  });

  it("puts a picked day, Needs review and a team into the address", async () => {
    const { container } = await show({ answer: day() });
    const dayBox = all(container, (e) => e.tagName === "INPUT" && e.getAttribute("type") === "date")[0];
    await type(dayBox, "0002-12-05"); // still being typed: not used yet
    expect(wrote()).toBeUndefined();
    await type(dayBox, "2026-12-05");
    expect(wrote()).toBe("/dashboard/staff-attendance?from=2026-12-05");
    await press(find(container, "button", "Needs review"));
    expect(wrote()).toBe("/dashboard/staff-attendance?from=2026-12-05&show=review");
    await type(find(container, "select", "Team"), "Sales");
    expect(wrote()).toBe("/dashboard/staff-attendance?from=2026-12-05&show=review&team=Sales");
    await settle();
    expect(asked()).toEqual({ office: null, from: "2026-12-05", show: "review", team: "Sales" });
  });

  it("approves a mark with its id", async () => {
    const { container } = await show({ answer: day() });
    await press(find(container, "button", "Approve Asha, check-in 09:20 AM"));
    expect(api.attendance.act).toHaveBeenCalledWith("review", { id: 7, d: "approved" }, null);
  });

  it("asks before rejecting, and stays open when the server refuses", async () => {
    const { container } = await show({ answer: day() });
    await press(find(container, "button", "Reject Asha, check-in 09:20 AM"));
    expect(api.attendance.act).not.toHaveBeenCalled();
    expect(container.textContent).toContain("Reject this check-in?");
    api.attendance.act.mockRejectedValueOnce(new Error("Check-in not found."));
    await press(find(container, "button", "Reject"));
    expect(api.attendance.act).toHaveBeenCalledWith("review", { id: 7, d: "rejected" }, null);
    expect(sonner.toast.error).toHaveBeenCalledWith("Check-in not found.");
    expect(container.textContent).toContain("Reject this check-in?");
    await press(find(container, "button", "Reject"));
    expect(container.textContent).not.toContain("Reject this check-in?");
  });

  it("shows no Approve or Reject without the right, and what was decided", async () => {
    const { container } = await show({ answer: day({ marks: [mark({ can_review: false, review: "approved", reviewed: "approved by Priya (HR)" })] }) });
    expect(has(container, "button", /^(Approve|Reject) /)).toBe(false);
    expect(container.textContent).toContain("approved by Priya (HR)");
  });

  it("hides the downloads, the salary card and the waiting link without those rights", async () => {
    const { container } = await show({ answer: day({ files: [] }), can: ["view", "review"] });
    expect(container.textContent).not.toContain("Excel downloads");
    expect(container.textContent).not.toContain("Open the Salary page");
    expect(container.textContent).not.toContain("waiting");
  });

  it("says so when there is nobody and nothing yet", async () => {
    const { container } = await show({ answer: day({ people: [], marks: [], alerts: { total: 0, more: 0, list: [] } }) });
    expect(container.textContent).toContain("No staff yet.");
    expect(container.textContent).toContain("No marks yet.");
    expect(container.textContent).toContain("Nothing needs review on this day.");
  });

  it("links an alert to that person's day and the waiting ones to Leave", async () => {
    const { container } = await show({ answer: day() });
    expect(find(container, "a", /^Asha · 09:20 AM check-in/).getAttribute("href")).toBe("/dashboard/staff-attendance/calendar?staff=3&day=2026-12-22");
    expect(find(container, "a", "2 leave / requests waiting").getAttribute("href")).toBe("/dashboard/staff-attendance/leave");
  });

  it("downloads the picked file, and a refresh every minute keeps the dates being typed", async () => {
    const every = vi.spyOn(globalThis, "setInterval");
    const { container } = await show({ answer: day() });
    const refresh = every.mock.calls.find(([, ms]) => ms === 60_000)?.[0] as () => void;
    const [from, to] = all(container, (e) => e.tagName === "INPUT" && e.getAttribute("type") === "date").slice(1);
    await type(from, "2026-11-01");
    await type(to, "2026-11-30");
    await type(find(container, "select", "File"), "marks");

    const loads = api.attendance.page.mock.calls.length;
    fakeDocument.visibilityState = "hidden";
    refresh();
    expect(api.attendance.page.mock.calls.length).toBe(loads); // nobody is looking
    fakeDocument.visibilityState = "visible";
    refresh();
    await settle();
    expect(api.attendance.page.mock.calls.length).toBe(loads + 1);

    await submit(all(container, (e) => e.tagName === "FORM")[0]);
    expect(api.attendance.download).toHaveBeenCalledWith("excel", { office: null, type: "marks", from: "2026-11-01", to: "2026-11-30", team: "" });
    every.mockRestore();
  });

  it("opens a selfie larger", async () => {
    const { container } = await show({ answer: day() });
    await press(find(container, "button", "Open the selfie: Asha, check-in 09:20 AM"));
    expect(has(container, "dialog", "Selfie: Asha, check-in 09:20 AM")).toBe(true);
    await press(find(container, "button", "Close"));
    expect(has(container, "dialog", /Selfie/)).toBe(false);
  });

  it("shows what went wrong, with Try again", async () => {
    const { container } = await show({ refused: "You do not have access to this page." });
    expect(container.textContent).toContain("You do not have access to this page.");
    expect(has(container, "button", "Try again")).toBe(true);
  });
});
