import { beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { attendance } from "@/lib/staffAttendance";
import { openScreen } from "../testing/kit";
import SettingsPage from "./page";
import type { SettingsData } from "./types";

vi.mock("@/lib/staffAttendance", () => import("../testing/mocks").then((m) => m.api));
vi.mock("next/navigation", () => import("../testing/mocks").then((m) => m.navigation));
vi.mock("next/link", () => import("../testing/mocks").then((m) => m.link));
vi.mock("@/components/ui/Select", () => import("../testing/mocks").then((m) => m.select));
vi.mock("sonner", () => import("../testing/mocks").then((m) => m.sonner));

// views.settings, as the server sends it: every name in VALUES.
const VALUES = {
  selfie_on: 1, staff_salary_on: 0, wifi_check_on: 1, remind_out_min: 30, forgot_out_min: 180, wa_number: "919000011111", weekly_off: "Sun",
  overtime_min_min: 0, offday_pay_x: 1, holiday_pay_x: 1.5, surprise_on: 1, surprise_per_day: 2, surprise_answer_min: 5, refuse_outside: 1,
  alerts_on: 1, alert_to: "", weekly_on: 1, weekly_bm_on: 1, weekly_late_n: 3, weekly_absent_n: 2, weekly_flag_n: 2, weekly_missed_n: 1,
  weekly_short_n: 2, summary_to: "919800000001", daily_bm_on: 0, summary_morning: "10:30", summary_evening: "19:30", leave_to: "919800000002",
  owner_to: "919800000001,919800000003", two_level: 0, permission_max_min: 120, keep_selfie_days: 365,
};
const SWITCHES = ["leave_on", "permission_on", "correction_on", "other_requests_on", "breaks_on", "overtime_on", "salary_on"];

const settings = (drive: Partial<SettingsData["drive"]> = {}): SettingsData => ({
  values: VALUES,
  switches: SWITCHES.map((key) => ({ key, label: `Switch ${key}`, note: "", on: key !== "breaks_on" })),
  limits: { remind_out_min: { min: 0, max: 600, step: 1 }, forgot_out_min: { min: 30, max: 900, step: 1 } },
  keep_selfie_days: [{ value: 365, label: "1 year" }, { value: 0, label: "Never delete" }],
  two_level: [{ value: 1, label: "Two: branch manager, then HR" }, { value: 0, label: "One: the first approver decides" }],
  weekly_off_text: "Sunday",
  drive: { configured: true, connected: false, email: "", ...drive },
  templates: {
    rows: [{ name: "leave_request", label: "Rejected", state: "bad", reason: "Too long" }], checked: "Not checked with Meta yet", error: "",
  },
});

const sent = () => vi.mocked(attendance.act).mock.calls.at(-1)?.[1];

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(attendance.page).mockResolvedValue(settings());
  vi.mocked(attendance.act).mockResolvedValue({ ok: true });
});

describe("Settings", () => {
  it("an untouched save sends only the summary times (the server checks them) and partial, never the attendance number", async () => {
    const s = await openScreen(<SettingsPage />);
    await s.press("Save settings");
    expect(sent()).toEqual({ summary_morning: "10:30", summary_evening: "19:30", partial: "1" });
  });

  it("sends only what was changed, a switch as \"1\" or \"0\", so a change saved by someone else meanwhile stays", async () => {
    const s = await openScreen(<SettingsPage />);
    await s.type("Remind to check out", "45");
    await s.press("Instant alerts");
    await s.press("Switch breaks_on");
    await s.type("Company weekly off", "Sat, Sun");
    await s.type("Company weekly off", "Sun"); // put back: not a change
    await s.press("Save settings");
    expect(sent()).toEqual({
      remind_out_min: "45", alerts_on: "0", breaks_on: "1", summary_morning: "10:30", summary_evening: "19:30", partial: "1",
    });
    expect(s.text()).toContain("All changes are saved");
  });

  it("a changed summary time is sent as typed", async () => {
    const s = await openScreen(<SettingsPage />);
    await s.type("Morning summary", "09:15");
    await s.press("Save settings");
    expect(sent()).toEqual({ summary_morning: "09:15", summary_evening: "19:30", partial: "1" });
  });

  it("shows the attendance number and gives no field to change it", async () => {
    const s = await openScreen(<SettingsPage />);
    expect(s.text()).toContain("+919000011111");
    expect(s.text()).toContain("The Anril team sets it");
    expect(() => s.field("Attendance WhatsApp number")).toThrow();
  });

  it("a refused save keeps what was typed; a saved one is shown as saved", async () => {
    vi.mocked(attendance.act).mockRejectedValueOnce(new Error("Please set both summary times."));
    const s = await openScreen(<SettingsPage />);
    await s.type("Remind to check out", "45");
    await s.press("Instant alerts"); // a switch is a change too
    expect(s.text()).toContain("Changes not saved yet");
    await s.press("Save settings");
    expect(toast.error).toHaveBeenCalledWith("Please set both summary times.");
    expect(s.field("Remind to check out").props.value).toBe("45");

    vi.mocked(attendance.page).mockResolvedValue(settings());
    await s.press("Save settings");
    expect(sent()).toEqual({ remind_out_min: "45", alerts_on: "0", summary_morning: "10:30", summary_evening: "19:30", partial: "1" });
    expect(s.text()).toContain("All changes are saved");
  });

  it("number fields can't be left empty", async () => {
    const s = await openScreen(<SettingsPage />);
    expect(s.field("Remind to check out").props).toMatchObject({ required: true, min: 0, max: 600, type: "number" });
    expect(s.field("Morning summary").props).toMatchObject({ required: true, type: "time" });
  });

  it("Undo puts back what the server has", async () => {
    const s = await openScreen(<SettingsPage />);
    await s.type("Company weekly off", "Sat, Sun");
    await s.press("Undo");
    expect(s.field("Company weekly off").props.value).toBe("Sun");
    expect(s.has("Undo")).toBe(false);
  });

  it("connects Google Drive only when everything is saved", async () => {
    vi.mocked(attendance.driveConnect).mockRejectedValue(new Error("Google Drive is not set up on this server yet."));
    const s = await openScreen(<SettingsPage />);
    await s.type("Minutes to answer", "9");
    expect(s.button("Connect Google Drive").props.disabled).toBe(true);
    await s.press("Undo");
    await s.press("Connect Google Drive");
    expect(attendance.driveConnect).toHaveBeenCalled();
    expect(toast.error).toHaveBeenCalledWith("Google Drive is not set up on this server yet.");

    const go = vi.fn();
    vi.stubGlobal("location", { assign: go });
    vi.mocked(attendance.driveConnect).mockResolvedValue({ url: "https://accounts.google.com/o/oauth2/auth?x=1" });
    await s.press("Connect Google Drive");
    expect(go).toHaveBeenCalledWith("https://accounts.google.com/o/oauth2/auth?x=1");
    vi.unstubAllGlobals();
  });

  it("asks before it disconnects Google Drive", async () => {
    vi.mocked(attendance.page).mockResolvedValue(settings({ connected: true, email: "office@example.com" }));
    const s = await openScreen(<SettingsPage />);
    expect(s.text()).toContain("office@example.com");
    await s.press("Disconnect Google Drive");
    expect(attendance.act).not.toHaveBeenCalled();
    await s.press("Disconnect");
    expect(attendance.act).toHaveBeenCalledWith("drive-disconnect", {}, null);
  });

  it("has no Google Drive card when this server can't do it; shows the templates", async () => {
    vi.mocked(attendance.page).mockResolvedValue(settings({ configured: false }));
    const s = await openScreen(<SettingsPage />);
    expect(s.text()).not.toContain("Google Drive");
    expect(s.text()).toContain("leave_request");
    expect(s.text()).toContain("Reason: Too long");
    expect(s.text()).toContain("Set up templates");
  });
});
