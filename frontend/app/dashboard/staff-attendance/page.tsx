"use client";

import { useCallback, useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import { api } from "@/lib/api";
import { rememberAttendance } from "@/lib/staffAttendanceLogout";

/* Staff Attendance: the attendance panel (its own service) shown inside Anril, signed in as this business's owner.
 * Not the telecallers' attendance, which is Team > Attendance. */
export default function StaffAttendancePage() {
  const [url, setUrl] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const open = useCallback(async () => {
    setError(null);
    setUrl(null);
    try {
      const link = (await api.staffAttendance.link()).url;
      rememberAttendance(link);
      setUrl(link);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not open Staff Attendance.");
    }
  }, []);

  useEffect(() => {
    void open();
  }, [open]);

  if (error) {
    return (
      <div className="rounded-card border border-border bg-white p-6 text-center shadow-sm">
        <p className="text-sm text-ink">{error}</p>
        <button type="button" onClick={() => void open()} className="btn-primary mt-4 justify-center">Try again</button>
      </div>
    );
  }
  if (!url) {
    return (
      <div className="flex items-center justify-center gap-2 p-10 text-sm text-ink-muted">
        <Loader2 size={16} className="animate-spin" /> Opening Staff Attendance
      </div>
    );
  }
  return (
    <iframe
      src={url}
      title="Staff Attendance"
      // The panel asks for the office location ("Use my location"); nothing else is allowed from inside the frame.
      allow="geolocation"
      referrerPolicy="no-referrer"
      className="h-[calc(100dvh-10rem)] min-h-[480px] w-full rounded-card border border-border bg-white shadow-sm"
    />
  );
}
