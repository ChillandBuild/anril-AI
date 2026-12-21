/** The numbers of one person (or of all together) in Reports and on the printed month: _numbers in views.py. */
export interface Numbers {
  work: number;
  present: number;
  late: number;
  absent: number;
  leave: number;
  unpaid: number;
  off: number;
  holidays: number;
  hours: string;
  overtime: string;
  short: number;
  flagged: number;
}

export interface PersonTotals extends Numbers {
  id: number;
  name: string;
  left: boolean;
  where: string;
}

const COLUMNS: { key: keyof Numbers; label: string }[] = [
  { key: "work", label: "Working days" }, { key: "present", label: "Present" }, { key: "late", label: "Late" }, { key: "absent", label: "Absent" },
  { key: "leave", label: "Leave" }, { key: "unpaid", label: "Loss of pay (days)" }, { key: "off", label: "Weekly offs" }, { key: "holidays", label: "Holidays" },
  { key: "hours", label: "Hours" }, { key: "overtime", label: "Overtime (h)" }, { key: "short", label: "Short hours (days)" },
  { key: "flagged", label: "Days flagged" },
];

/** overtime: the company uses it (else its column is not shown anywhere). */
export const columns = (overtime: boolean) => COLUMNS.filter((c) => overtime || c.key !== "overtime");

export const WHAT_COUNTS = "Present = days with a check-in. Leave counts a half day as 0.5. Loss of pay = leave beyond the balance or an unpaid leave type. "
  + "Hours are net of breaks. Short hours = flexible-shift days under the hours needed.";
