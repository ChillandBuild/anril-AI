import "./dom";
// Loaded now, while navigator is still the real one: React DOM reads it once, and a test may stub it later.
import "react-dom/client";
import { beforeEach, vi } from "vitest";
import type { ReactNode } from "react";
import type { AttendanceMe } from "@/lib/staffAttendance";
import { AttendanceContext } from "../context";
import { button, click, field, findButton, render, settle, text, type } from "./dom";
import { api, nav, sonner } from "./mocks";

/* How a screen test opens a screen. The test file points vi.mock at ./mocks for @/lib/staffAttendance, next/navigation,
 * next/link, @/components/ui/Select and sonner. */

const ALL_RIGHTS = ["view", "review", "leave", "excel", "salary", "log"];

const me: AttendanceMe = {
  name: "Priya", role: "hr", role_name: "HR", company: "Bloom", can: [], office: null, offices: [], today: "2026-12-22", number: "91",
};

/** A screen inside Staff Attendance, signed in with these rights, at this address. The server answers `answer` (or refuses with
 * `refused`); with neither, the test has set what it answers. */
export async function open(ui: ReactNode, { address, answer, refused, can = ALL_RIGHTS, office = null }: {
  address?: string; answer?: unknown; refused?: string; can?: string[]; office?: number | null;
} = {}) {
  if (address !== undefined) nav.query = address;
  if (refused) api.attendance.page.mockRejectedValue(new Error(refused));
  else if (answer !== undefined) api.attendance.page.mockResolvedValue(answer);
  const shared = { me: { ...me, can }, office, can: (right: string) => can.includes(right), refresh: async () => {} };
  return render(<AttendanceContext.Provider value={shared}>{ui}</AttendanceContext.Provider>);
}

/** The last filters the screen asked the server with. */
export const asked = () => api.attendance.page.mock.lastCall?.[1];

/** The address the screen wrote last. */
export const wrote = () => nav.replace.mock.lastCall?.[0];

/** The forms sent with one action. */
export const sent = (name: string) => api.attendance.act.mock.calls.filter((c) => c[0] === name).map((c) => c[1]);

const ADMIN_RIGHTS = ["settings", "offices", "features", "users", "log"];

/** A screen, with things found and pressed by their names: s.press("Save"), s.type("Name", "Asha"). */
export async function openScreen(ui: ReactNode, can = ADMIN_RIGHTS) {
  const { unmount } = await open(ui, { can });
  return {
    text,
    has: (name: string) => findButton(name) !== null,
    button,
    field,
    type: (label: string, value: string) => type(field(label), value),
    press: (name: string) => click(button(name)),
    wait: settle,
    close: unmount,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  nav.query = "";
  api.attendance.selfie.mockResolvedValue("blob:selfie");
  api.attendance.act.mockResolvedValue({ ok: true });
  api.attendance.download.mockResolvedValue(undefined);
  sonner.toast.error.mockReset();
});
