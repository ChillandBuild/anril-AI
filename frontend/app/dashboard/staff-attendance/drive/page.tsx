"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { attendance } from "@/lib/staffAttendance";
import { textOf } from "../context";
import { Card, NotYet } from "../parts";
import { ROOT } from "../tabs";

/** Google sends the owner back here after "Connect Google Drive" (Settings), with a code we hand to our server once. */
export default function DriveReturnPage() {
  const router = useRouter();
  const sent = useRef(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (sent.current) return;
    sent.current = true;
    const back = new URLSearchParams(window.location.search);
    const code = back.get("code");
    const state = back.get("state");
    window.history.replaceState(null, "", window.location.pathname); // the code is a key: not in the address or the history
    if (!code || !state) {
      setError("Google Drive was not connected.");
      return;
    }
    attendance.driveFinish(code, state).then(
      ({ email }) => {
        toast.success(`Google Drive connected (${email}).`);
        router.replace(`${ROOT}/settings`);
      },
      (e) => setError(textOf(e, "Google Drive was not connected.")),
    );
  }, [router]);

  if (!error) return <NotYet error={null} onRetry={() => {}} />;
  return (
    <Card className="text-center">
      <p className="text-sm text-ink" role="alert">{error}</p>
      <button type="button" onClick={() => router.replace(`${ROOT}/settings`)} className="btn-primary mt-4 justify-center">Back to Settings</button>
    </Card>
  );
}
