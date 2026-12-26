"use client";
import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";

/** Read access for the current authenticated session. Errors and malformed responses fail closed. */
export async function getSettingsAccess(): Promise<boolean> {
  try {
    const result = await apiFetch<{ settings_enabled?: unknown }>("/api/v1/companions/config/access", { cache: "no-store" });
    return result?.settings_enabled === true;
  } catch {
    return false;
  }
}

export function useSettingsScreen(): boolean {
  const [enabled, setEnabled] = useState(false);
  useEffect(() => {
    let active = true;
    void getSettingsAccess().then((value) => { if (active) setEnabled(value); });
    return () => { active = false; };
  }, []);
  return enabled;
}

/** Stage timings exist only for requests logged with diagnostics (DRAFT_companion_request_diagnostics.sql).
 *  With none measured, the latency and failure panels would only say "Not measured" or "no failures". */
export function hasMeasuredDiagnostics(analytics: { measured_requests: number } | null | undefined): boolean {
  return (analytics?.measured_requests ?? 0) > 0;
}
