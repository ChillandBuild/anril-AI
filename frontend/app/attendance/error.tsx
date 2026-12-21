"use client";

import { Failed } from "./ui";

// Its own, because app/error.tsx reports the page's address, and here the address is the person's key.
export default function AttendanceError({ reset }: { reset: () => void }) {
  return <Failed sentence="" onRetry={reset} />;
}
