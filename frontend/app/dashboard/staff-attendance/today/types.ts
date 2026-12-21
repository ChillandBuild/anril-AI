import type { Option } from "../forms";

/** What "today" answers (backend/app/staff_attendance/views.py). */

export interface PersonNow {
  id: number;
  name: string;
  where: string;
  status: string;
  kind: string;
  in: string;
  out: string;
  hours: string;
  short: string;
  break: string;
  long_break: string;
  overtime: string;
  shift: string;
  roster: boolean;
  checks: string;
}

export interface Mark {
  id: number;
  staff_id: number;
  selfie: "yes" | "deleted" | "";
  name: string;
  office: string;
  in: boolean;
  time: string;
  status: string;
  map: string | null;
  distance: string;
  gps: string;
  wifi: "Office" | "Not office" | "";
  qr: boolean;
  flags: string;
  review: "ok" | "needs_review" | "approved" | "rejected";
  reviewed: string;
  can_review: boolean;
}

export interface SurpriseCheck {
  staff_id: number;
  name: string;
  office: string;
  sent: string;
  result: string;
  tone: string;
  answered: string;
  map: string | null;
  distance: string;
  note: string;
}

export interface Alert {
  staff_id: number;
  at: number;
  who: string;
  what: string;
}

export interface TodayData {
  day: string;
  show: "all" | "review";
  team: string;
  teams: string[];
  overtime: boolean;
  counts: { key: string; label: string; n: number }[];
  waiting: number;
  alerts: { total: number; more: number; list: Alert[] };
  people: PersonNow[];
  marks: Mark[];
  surprise: { on: boolean; list: SurpriseCheck[] };
  files: Option<string>[];
  files_from: string;
  files_to: string;
}
