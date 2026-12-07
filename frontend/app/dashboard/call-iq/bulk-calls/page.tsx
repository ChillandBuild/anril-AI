"use client";

import { BulkCallsTab } from "@/components/call-iq/BulkCallsTab";
import { CallIqGate, CallIqPage } from "@/components/call-iq/CallIqShell";
import { canOpenBulkCalls } from "@/lib/callIqApi";

export default function CallIqBulkCallsPage() {
  return (
    <CallIqGate allow={canOpenBulkCalls}>
      <CallIqPage title="Bulk Calls" intro="Call a list of people with a recorded message and see who is interested.">
        <BulkCallsTab />
      </CallIqPage>
    </CallIqGate>
  );
}
