import type { Option } from "../forms";

/* What views.staff answers (backend/app/staff_attendance/views.py). */

export interface PersonEdit {
  name: string;
  phone: string;
  branch_id: string | number | null;
  shift_id: string | number | null;
  team: string;
  field_staff: boolean;
  level: string;
  /** As typed: "Sun,Sat2", "none"; "default" = the company's or the shift's rule. */
  weekly_off: string;
  joined_on: string;
  monthly_salary?: string | number | null;
}

export interface Person {
  id: number;
  name: string;
  phone: string;
  phone_text: string;
  level: string;
  tamil: boolean;
  consent: { ok: boolean; text: string; when: string };
  can_welcome: boolean;
  office: string;
  team: string;
  can_team: boolean;
  shift: string;
  shift_label: string;
  weekly_off: string;
  joined_on: string;
  left_on: string;
  active: boolean;
  can: "remove" | "keep" | "add_back" | "";
  salary_text?: string;
  edit: PersonEdit;
}

export interface ShiftEdit {
  id: string | number;
  name: string;
  kind: "fixed" | "flexible";
  start_time: string;
  end_time: string;
  split_time: string;
  grace_min: string | number;
  hours_needed: string | number;
  window_start: string;
  window_end: string;
  break_mode: "none" | "fixed" | "marked";
  break_min: string | number;
  weekly_off: string;
}

export interface Shift {
  id: number;
  name: string;
  default: boolean;
  flexible: boolean;
  times: string;
  split: string;
  split_middle: boolean;
  late: string;
  break: string;
  weekly_off: string;
  people: number;
  can_edit: boolean;
  can_default: boolean;
  can_remove: boolean;
  edit: ShiftEdit;
}

export interface StaffScreen {
  team: string;
  teams: string[];
  can_add: boolean;
  can_shifts: boolean;
  shows_salary: boolean;
  today: string;
  people: Person[];
  form: { offices: Option[]; shifts: Option[]; levels: Option[]; weekly_offs: string[]; company_weekly_off: string };
  shifts: Shift[];
}

