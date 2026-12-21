import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { attendance, type AttendanceMe } from "@/lib/staffAttendance";
import { button, click, field, render, text, type } from "./testing/dom";
import "./testing/kit";
import { AttendanceShell } from "./AttendanceShell";
import { useAttendance } from "./context";

vi.mock("@/lib/staffAttendance", () => import("./testing/mocks").then((m) => m.api));
vi.mock("next/navigation", () => import("./testing/mocks").then((m) => m.navigation));
vi.mock("next/link", () => import("./testing/mocks").then((m) => m.link));
vi.mock("@/components/ui/Select", () => import("./testing/mocks").then((m) => m.select));
vi.mock("sonner", () => import("./testing/mocks").then((m) => m.sonner));

const api = vi.mocked(attendance);
const NORTH = { id: 1, name: "North" }, SOUTH = { id: 2, name: "South" };
const me = (offices = [NORTH, SOUTH], office: number | null = null): AttendanceMe => ({
  name: "Priya", role: "hr", role_name: "HR", company: "Bloom", can: ["view"], office, offices, today: "2026-12-22", number: "91",
});

/** As the server answers /me: the office asked for when it is one of theirs, else none (services/staff_attendance.sign_in). */
const server = (offices = [NORTH, SOUTH]) =>
  api.me.mockImplementation(async (asked) => me(offices, offices.some((o) => o.id === asked) ? (asked as number) : null));

let storage: Map<string, string>;
beforeEach(() => {
  storage = new Map();
  vi.stubGlobal("sessionStorage", {
    getItem: (k: string) => storage.get(k) ?? null, setItem: (k: string, v: string) => void storage.set(k, v),
    removeItem: (k: string) => void storage.delete(k),
  });
});
afterEach(() => vi.unstubAllGlobals());

function Screen() {
  const { office, refresh } = useAttendance();
  return (
    <div>
      <p>Picked: {office ?? "all"}</p>
      <button type="button" onClick={() => void refresh()}>Ask again</button>
    </div>
  );
}

describe("the office picker", () => {
  it("an office that is gone after a change is no longer picked, here or in the tab's memory", async () => {
    server();
    await render(<AttendanceShell><Screen /></AttendanceShell>);
    await type(field("Office"), "2");
    expect(text()).toContain("Picked: 2");
    expect(storage.get("staff_attendance_office")).toBe("2");

    server([NORTH]);
    await click(button("Ask again"));
    expect(api.me).toHaveBeenLastCalledWith(2);
    expect(text()).toContain("Picked: all");
    expect(storage.has("staff_attendance_office")).toBe(false);
  });

  it("an office that is still there stays picked", async () => {
    server();
    await render(<AttendanceShell><Screen /></AttendanceShell>);
    await type(field("Office"), "1");
    await click(button("Ask again"));
    expect(text()).toContain("Picked: 1");
    expect(storage.get("staff_attendance_office")).toBe("1");
  });
});
