// The new AI & Memory settings screen (Release B). Off in production until Prem turns it on; panels that only make
// sense with it (writer comparison, the memory-controls promise, testing-only Playground) wait for it.
// Written out in full so Next inlines it at build time.
export function settingsScreenOn(): boolean {
  return ["1", "true"].includes(process.env.NEXT_PUBLIC_RELEASE_B_SETTINGS_UI_ENABLED ?? "");
}

/** Stage timings exist only for requests logged with diagnostics (DRAFT_companion_request_diagnostics.sql).
 *  With none measured, the latency and failure panels would only say "Not measured" or "no failures". */
export function hasMeasuredDiagnostics(analytics: { measured_requests: number } | null | undefined): boolean {
  return (analytics?.measured_requests ?? 0) > 0;
}
