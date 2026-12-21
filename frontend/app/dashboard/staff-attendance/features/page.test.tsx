import { beforeEach, describe, expect, it, vi } from "vitest";
import { attendance } from "@/lib/staffAttendance";
import { openScreen } from "../testing/kit";
import FeaturesPage from "./page";

vi.mock("@/lib/staffAttendance", () => import("../testing/mocks").then((m) => m.api));
vi.mock("next/navigation", () => import("../testing/mocks").then((m) => m.navigation));
vi.mock("next/link", () => import("../testing/mocks").then((m) => m.link));
vi.mock("@/components/ui/Select", () => import("../testing/mocks").then((m) => m.select));
vi.mock("sonner", () => import("../testing/mocks").then((m) => m.sonner));

const data = (alerts: boolean, qr = false) => ({
  company: [
    { key: "alerts", label: "Instant alerts", note: "WhatsApp alert", on: alerts },
    { key: "leave", label: "Leave apply", note: "Ask for leave", on: true },
  ],
  offices: [{ key: "qr:7", label: "Office QR · North", note: "Staff scan the code", on: qr }],
});
const isOn = (s: Awaited<ReturnType<typeof openScreen>>, name: string) => s.button(name).props["aria-checked"];

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(attendance.page).mockResolvedValue(data(true));
});

describe("Features", () => {
  it("sends the switch and moves it only after the server said yes", async () => {
    let answer = () => {};
    vi.mocked(attendance.act).mockReturnValue(new Promise((done) => (answer = () => done({ ok: true }))));
    const s = await openScreen(<FeaturesPage />);
    await s.press("Instant alerts");
    expect(attendance.act).toHaveBeenCalledWith("feature", { key: "alerts", on: false }, null);
    expect(isOn(s, "Instant alerts")).toBe(true);
    expect(s.button("Leave apply").props.disabled).toBe(true); // one at a time

    vi.mocked(attendance.page).mockResolvedValue(data(false));
    answer();
    await s.wait();
    expect(isOn(s, "Instant alerts")).toBe(false);
  });

  it("stays where it was when the server refuses", async () => {
    vi.mocked(attendance.act).mockRejectedValue(new Error("No."));
    const s = await openScreen(<FeaturesPage />);
    await s.press("Instant alerts");
    expect(isOn(s, "Instant alerts")).toBe(true);
    expect(s.button("Instant alerts").props.disabled).toBe(false);
  });

  it("links to Settings and Offices only for who may open them", async () => {
    const hr = await openScreen(<FeaturesPage />, ["features"]);
    expect(hr.text()).not.toContain("Numbers and times");
    expect(hr.text()).not.toContain("The screen link is on");
    const owner = await openScreen(<FeaturesPage />);
    expect(owner.text()).toContain("Numbers and times are in Settings");
  });

  it("says when there are no offices", async () => {
    vi.mocked(attendance.page).mockResolvedValue({ ...data(true), offices: [] });
    const s = await openScreen(<FeaturesPage />);
    expect(s.text()).toContain("No offices yet.");
  });
});
