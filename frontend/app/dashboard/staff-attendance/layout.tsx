import type { ReactNode } from "react";
import { AttendanceShell } from "./AttendanceShell";

export default function StaffAttendanceLayout({ children }: { children: ReactNode }) {
  return <AttendanceShell>{children}</AttendanceShell>;
}
