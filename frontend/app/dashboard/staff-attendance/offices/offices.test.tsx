import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { attendance } from "@/lib/staffAttendance";
import { all, button, click, field, findButton, link, text, type } from "../testing/dom";
import { open as show, sent } from "../testing/kit";
import OfficesPage from "./page";
import type { Office } from "./OfficeCard";

vi.mock("@/lib/staffAttendance", () => import("../testing/mocks").then((m) => m.api));
vi.mock("next/navigation", () => import("../testing/mocks").then((m) => m.navigation));
vi.mock("next/link", () => import("../testing/mocks").then((m) => m.link));
vi.mock("@/components/ui/Select", () => import("../testing/mocks").then((m) => m.select));
vi.mock("sonner", () => import("../testing/mocks").then((m) => m.sonner));

const api = vi.mocked(attendance);
type Answer = Awaited<ReturnType<typeof api.act>>;

const north: Office = {
  id: 3, name: "North", point: "11.0168, 76.9558", map: "https://maps.google.com/?q=11.0168,76.9558", radius_m: 150, office_ips: "203.0.113.10",
  learned: [{ id: 9, net: "2401:4900:1c2a:5f00::/64", text: "learned 6 Jan from 4 staff, last seen today" }],
  circles: [{ id: 5, name: "Back gate", point: "11.0175, 76.9562", map: "https://maps.google.com/?q=11.0175,76.9562", radius_m: 80 }],
  approver: "company approver", qr_on: true, screen_url: "https://att.example/screen/3-abc",
};

const offices = (more = {}) => ({
  my_ip: "49.207.1.1", my_net: "49.207.1.1", radius: { min: 30, max: 5000, usual: 150 }, offices: [north], ...more,
});
const open = (answer = offices()) => show(<OfficesPage />, { answer, can: ["view", "offices"] });

let where: (ok: (p: { coords: { latitude: number; longitude: number; accuracy: number } }) => void) => void;
const geolocation = { getCurrentPosition: vi.fn((ok: Parameters<typeof where>[0]) => where(ok)) };
const clipboard = { writeText: vi.fn(async () => undefined) };

beforeEach(() => {
  vi.clearAllMocks();
  api.act.mockResolvedValue({ ok: true } as Answer);
  where = (ok) => ok({ coords: { latitude: 11.01681234, longitude: 76.95581234, accuracy: 12 } });
  vi.stubGlobal("navigator", { geolocation, clipboard });
});
afterEach(() => vi.unstubAllGlobals());

describe("Offices", () => {
  it("adds an office with exactly the fields office-add reads", async () => {
    await open();
    await click(button("Add an office"));
    await type(field("Name"), "Erode");
    await type(field("Map point (lat, lng)"), "11.3, 77.7");
    await type(field("Circle (metres)"), "200");
    await click(button("Use my current address"));
    await type(field("Leave approver number(s)"), "919876543210");
    await click(button("Save office"));
    expect(sent("office-add")).toEqual([
      { name: "Erode", latlng: "11.3, 77.7", radius_m: "200", office_ips: "49.207.1.1", leave_to: "919876543210" },
    ]);
    expect(findButton("Save office")).toBeNull(); // closed after it was saved
  });

  it("keeps what was typed when the office is refused", async () => {
    api.act.mockRejectedValue(new Error("Please paste the map point like 11.0168, 76.9558."));
    await open();
    await click(button("Add an office"));
    await type(field("Name"), "Erode");
    await type(field("Map point (lat, lng)"), "here");
    await click(button("Save office"));
    expect(toast.error).toHaveBeenCalledWith("Please paste the map point like 11.0168, 76.9558.");
    expect(field("Name").value).toBe("Erode");
    expect(field("Map point (lat, lng)").value).toBe("here");
  });

  it("asks for this device's place only on the tap, and says when it is less exact than the circle", async () => {
    await open(offices({ offices: [] }));
    expect(geolocation.getCurrentPosition).not.toHaveBeenCalled();
    await click(button("Use my current place"));
    expect(field("Map point (lat, lng)").value).toBe("11.016812, 76.955812");
    expect(text()).toContain("Accurate to about 12 m.");
    where = (ok) => ok({ coords: { latitude: 11, longitude: 77, accuracy: 900 } });
    await click(button("Use my current place"));
    expect(text()).toContain("the accuracy is poor: about 900 m");
  });

  it("offers no current address when this visit is not from an office address", async () => {
    await open(offices({ my_net: "", my_ip: "10.0.0.4" }));
    expect(findButton("Use my current address for North")).toBeNull();
    expect(text()).toContain("which is not an office address");
  });

  it("saves the circle size and the WiFi address of one office", async () => {
    await open();
    await type(field("Circle of North (metres)"), "220");
    await click(all("button").find((b) => b.textContent === "Save")!);
    await click(button("Use my current address for North"));
    await click(button("Save address"));
    expect(sent("office-radius")).toEqual([{ id: 3, radius_m: "220" }]);
    expect(sent("office-wifi")).toEqual([{ id: 3, office_ips: "49.207.1.1" }]);
  });

  it("asks before removing an office, a circle or a learned address", async () => {
    await open();
    await click(button("Remove North"));
    expect(text()).toContain("Its staff stay, without an office");
    await click(button("Remove office"));
    await click(button("Remove circle Back gate of North"));
    await click(button("Remove circle"));
    await click(button("Forget 2401:4900:1c2a:5f00::/64"));
    await click(button("Forget it"));
    expect(sent("office-delete")).toEqual([{ id: 3 }]);
    expect(sent("circle-delete")).toEqual([{ id: 5 }]);
    expect(sent("office-wifi-forget")).toEqual([{ id: 9 }]);
  });

  it("adds an extra circle with the fields circle-add reads", async () => {
    await open();
    await click(button("Add another circle to North"));
    await type(field("Circle name"), "Parking");
    await type(field("Map point (lat, lng)"), "11.02, 76.96");
    await type(field("Circle (metres)"), "60");
    await click(button("Add circle"));
    expect(sent("circle-add")).toEqual([{ branch_id: 3, name: "Parking", latlng: "11.02, 76.96", radius_m: "60" }]);
  });

  it("turns the office QR off, copies the screen link and makes a new one after a question", async () => {
    await open();
    await click(button("Office QR for North"));
    expect(sent("office-qr")).toEqual([{ id: 3, on: false }]);
    await click(button("Copy the screen link of North"));
    expect(clipboard.writeText).toHaveBeenCalledWith("https://att.example/screen/3-abc");
    expect(link("Open the screen of North (new tab)")?.attributes.href).toBe("https://att.example/screen/3-abc");
    await click(button("New screen link for North"));
    expect(sent("office-screen")).toEqual([]);
    await click(button("Make a new link"));
    expect(sent("office-screen")).toEqual([{ id: 3 }]);
  });

  it("shows maps as links only", async () => {
    await open();
    expect(link("Map of North (opens Google Maps)")?.attributes.href).toBe("https://maps.google.com/?q=11.0168,76.9558");
    expect(all("iframe")).toEqual([]);
  });

  it("opens the form at once when there is no office yet", async () => {
    await open(offices({ offices: [] }));
    expect(text()).toContain("No office saved yet.");
    expect(findButton("Save office")).not.toBeNull();
  });
});
