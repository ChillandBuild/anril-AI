import { beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { attendance } from "@/lib/staffAttendance";
import { openScreen } from "../testing/kit";
import LoginsPage from "./page";
import type { Login, LoginsData } from "./types";

vi.mock("@/lib/staffAttendance", () => import("../testing/mocks").then((m) => m.api));
vi.mock("next/navigation", () => import("../testing/mocks").then((m) => m.navigation));
vi.mock("next/link", () => import("../testing/mocks").then((m) => m.link));
vi.mock("@/components/ui/Select", () => import("../testing/mocks").then((m) => m.select));
vi.mock("sonner", () => import("../testing/mocks").then((m) => m.sonner));

const login = (over: Partial<Login>): Login => ({
  id: 1, name: "Asha", role: "owner", role_name: "Owner", branch_id: null, office: "All", phone: "", phone_text: "", signs_in: true,
  active: true, you: false, staff_id: null, own_staff: "", by_number: false, can_role: true, can_switch: true, ...over,
});

const data = (over: Partial<LoginsData> = {}): LoginsData => ({
  users: [
    login({ id: 1, you: true, can_role: false, can_switch: false }),
    login({ id: 2, name: "Priya", role: "hr", role_name: "HR", phone: "919800000002", phone_text: "91 98000 00002", own_staff: "Priya K",
      by_number: true }),
    login({ id: 3, name: "Ravi", role: "branch_manager", role_name: "Branch manager", branch_id: 7, office: "North", signs_in: false,
      active: false }),
  ],
  team: [{ anril_user_id: "u7", name: "Kavin", role: "agent" }],
  roles: [{ value: "hr", label: "HR" }, { value: "branch_manager", label: "Branch manager" }, { value: "owner", label: "Owner" }],
  offices: [{ value: 7, label: "North" }, { value: 8, label: "South" }],
  staff: [{ value: "", label: "– not on staff –" }, { value: 40, label: "Priya K (91 98000 00002)" }],
  ...over,
});

const last = () => vi.mocked(attendance.act).mock.calls.at(-1)?.slice(0, 2);

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(attendance.page).mockResolvedValue(data());
  vi.mocked(attendance.act).mockResolvedValue({ ok: true });
});

describe("Logins", () => {
  it("lists who may see and approve, and says where new Anril logins are made", async () => {
    const s = await openScreen(<LoginsPage />);
    expect(s.text()).toContain("Roles & access");
    expect(s.text()).toContain("Staff record: Priya K (same number)");
    expect(s.text()).toContain("Switched off");
    expect(s.has("Switch off Asha")).toBe(false); // their own login
    expect(s.has("Switch on Ravi")).toBe(true);
  });

  it("adds a team member: the name comes from the pick", async () => {
    const s = await openScreen(<LoginsPage />);
    await s.press("Add a person");
    expect(s.button("Add").props.disabled).toBe(true); // nobody picked yet
    await s.type("Team member", "u7");
    expect(s.field("Name").props.value).toBe("Kavin");
    await s.press("Branch manager");
    await s.type("Office", "8");
    await s.type("Also on staff as", "40");
    await s.press("Add");
    expect(last()).toEqual(["user-add", { name: "Kavin", role: "branch_manager", branch_id: "8", phone: "", anril_user_id: "u7",
      staff_id: "40" }]);
    expect(s.has("Add")).toBe(false); // closed after it was saved
  });

  it("adds somebody on WhatsApp only; a refusal keeps what was typed", async () => {
    vi.mocked(attendance.act).mockRejectedValueOnce(new Error("Please type the full number with country code, e.g. 919876543210."));
    const s = await openScreen(<LoginsPage />);
    await s.press("Add a person");
    await s.press("WhatsApp only");
    expect(() => s.field("Team member")).toThrow();
    await s.type("Name", "Mani");
    await s.type("WhatsApp number", "98765");
    await s.press("Add");
    expect(last()).toEqual(["user-add", { name: "Mani", role: "hr", branch_id: "", phone: "98765", anril_user_id: "", staff_id: "" }]);
    expect(toast.error).toHaveBeenCalledWith("Please type the full number with country code, e.g. 919876543210.");
    expect(s.field("Name").props.value).toBe("Mani");
    expect(s.field("WhatsApp number").props.value).toBe("98765");
  });

  it("says so when everybody in the Anril team is in the list", async () => {
    vi.mocked(attendance.page).mockResolvedValue(data({ team: [] }));
    const s = await openScreen(<LoginsPage />);
    await s.press("Add a person");
    expect(s.text()).toContain("Everybody in your Anril team is in the list already");
    expect(s.has("Add")).toBe(false);
  });

  it("an edit sends only what was changed", async () => {
    const s = await openScreen(<LoginsPage />);
    await s.press("Edit Priya");
    await s.type("WhatsApp number", "919800000099");
    await s.press("Save");
    expect(last()).toEqual(["user-update", { id: 2, phone: "919800000099" }]);
  });

  it("a branch manager needs an office", async () => {
    const s = await openScreen(<LoginsPage />);
    await s.press("Edit Priya");
    expect(() => s.field("Office")).toThrow();
    await s.press("Branch manager");
    await s.type("Office", "7");
    await s.press("Save");
    expect(last()).toEqual(["user-update", { id: 2, role: "branch_manager", branch_id: "7" }]);
  });

  it("of their own login only the number can be changed", async () => {
    const s = await openScreen(<LoginsPage />);
    await s.press("Edit Asha");
    expect(() => s.field("Name")).toThrow();
    await s.type("WhatsApp number", "919800000001");
    await s.press("Save");
    expect(last()).toEqual(["user-update", { id: 1, phone: "919800000001" }]);
  });

  it("links the staff record", async () => {
    const s = await openScreen(<LoginsPage />);
    await s.press("Edit Priya");
    expect(s.button("Save staff record").props.disabled).toBe(true);
    await s.type("Also on staff as", "40");
    await s.press("Save staff record");
    expect(last()).toEqual(["user-staff", { id: 2, staff_id: "40" }]);
  });

  it("asks before switching somebody off; switching on needs no question", async () => {
    const s = await openScreen(<LoginsPage />);
    await s.press("Switch off Priya");
    expect(attendance.act).not.toHaveBeenCalled();
    expect(s.text()).toContain("Switch off Priya?");
    await s.press("Switch off");
    expect(last()).toEqual(["user-active", { id: 2, on: false }]);
    await s.press("Switch on Ravi");
    expect(last()).toEqual(["user-active", { id: 3, on: true }]);
  });
});
