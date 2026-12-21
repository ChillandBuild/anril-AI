import type { Option } from "../forms";

/** What "calendar" answers: month_grid and day_detail in backend/app/staff_attendance/calendar.py. */

export interface Cell {
  day: string;
  n: number;
  kind: string | null;
  code: string;
  title: string;
  flag: boolean;
}

export interface MonthGrid {
  title: string;
  weekdays: string[];
  lead: number;
  cells: Cell[];
  legend: { kind: string; label: string }[];
  prev: string;
  next: string | null;
}

export interface Line {
  label: string;
  value: string;
  tone: "good" | "warn" | "bad" | "leave" | "holiday" | "";
}

export interface DayMark {
  id: number;
  title: string;
  status: string;
  review: string;
  review_text: string;
  map: string | null;
  where: string;
  checks: string;
  flags: string;
  selfie: boolean;
}

export interface DayDetail {
  title: string;
  lines: Line[];
  marks: DayMark[];
  breaks: Line[];
  checks: Line[];
  requests: Line[];
  note: string;
}

export interface CalendarData {
  people: Option<number>[];
  staff: number | null;
  month: string;
  day: string | null;
  grid: MonthGrid | null;
  detail: DayDetail | null;
}
