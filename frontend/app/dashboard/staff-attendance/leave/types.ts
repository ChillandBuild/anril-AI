import type { Option } from "../forms";

/* What views.leave answers (backend/app/staff_attendance/views.py). */

export type Status = "pending" | "approved" | "rejected" | "cancelled";
export type Decision = "approved" | "rejected";

export interface Waiting {
  key: string;
  id: number;
  request: boolean;
  staff_id: number;
  name: string;
  type: string;
  when: string;
  reason: string;
  balance: string;
  step: string;
  can_decide: boolean;
  approve: string;
  why_not: string;
}

export interface Leave {
  id: number;
  staff_id: number;
  name: string;
  type: string;
  dates: string;
  days: number;
  reason: string;
  status: Status;
  from: string;
  decided: string;
  can_decide: boolean;
  can_cancel: boolean;
}

export interface OtherRequest {
  id: number; staff_id: number; name: string; kind: string; when: string; reason: string; status: Status; decided: string;
}

export interface LeaveType { id: number; name: string; comp_off: boolean; per_year: number; carry_max: number; paid: boolean; active: boolean }

export interface Holiday { day: string; name: string; label: string }

export interface LeaveScreen {
  pending: Waiting[];
  approve_all: string[];
  tabs: { key: Status | "all"; n: number | null }[];
  status: Status | "all";
  staff: number | null;
  leaves: Leave[];
  requests: OtherRequest[];
  people: (Option & { can_add: boolean })[];
  types: string[];
  balances: { year: string; types: string[]; rows: { id: number; name: string; left: (number | null)[]; unpaid: number }[] };
  leave_types: LeaveType[] | null;
  holidays: Holiday[] | null;
}

export const STATUS_NAME: Record<Status | "all", string> = {
  pending: "Waiting", approved: "Approved", rejected: "Rejected", cancelled: "Cancelled", all: "All",
};
