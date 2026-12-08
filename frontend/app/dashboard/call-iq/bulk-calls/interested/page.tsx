"use client";

import { CallIqGate, CallIqPage } from "@/components/call-iq/CallIqShell";
import { InterestedLeads } from "@/components/call-iq/InterestedLeads";
import { canOpenInterested } from "@/lib/callIqApi";

export default function CallIqInterestedPage() {
  return (
    <CallIqGate allow={canOpenInterested}>
      <CallIqPage title="Interested" intro="People who pressed 1 on a bulk call, or called your Bulk Calls number back. The first person to tap Take gets them.">
        <InterestedLeads />
      </CallIqPage>
    </CallIqGate>
  );
}
