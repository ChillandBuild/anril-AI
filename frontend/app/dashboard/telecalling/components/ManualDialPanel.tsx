"use client";
import { useState } from "react";
import DialChecks from "./DialChecks";
import DialMatches from "./DialMatches";
import NumpadDialer from "./NumpadDialer";
import type { DialCheckState } from "../lib/dialCheck";
import type { DialMatch } from "../lib/dialLookup";
import type { Lead } from "@/lib/api";
import type { CallingCockpit } from "../lib/useCallingCockpit";

/**
 * The "Manual Dial" panel: a numpad wired to the calling cockpit. Used inside the Dialer
 * (the AdminView / CallerView "Manual Dial" tab). Below xl the right pane is hidden, so the
 * checks show here instead.
 */
export default function ManualDialPanel({
  cockpit,
  readOnly,
  dialCheck,
  yourName,
  todayBy,
}: {
  cockpit: CallingCockpit;
  readOnly: boolean;
  dialCheck: DialCheckState;
  yourName?: string | null;
  todayBy?: string;
}) {
  const { manualPhone, setManualPhone } = cockpit;
  const blocked = dialCheck.check && !dialCheck.check.can_call ? dialCheck.check.blocked_reason : null;
  // The customer picked from the matches. It only counts while the pad still shows the text it was picked at.
  const [picked, setPicked] = useState<{ match: DialMatch; text: string } | null>(null);
  const selected = picked && picked.text === manualPhone ? picked.match : null;

  function onPick(m: DialMatch) {
    if (selected?.id === m.id) {
      setPicked(null);
      return;
    }
    const text = m.phone_hidden || !m.phone ? manualPhone : m.phone;
    if (text !== manualPhone) setManualPhone(text);
    setPicked({ match: m, text });
  }

  function onCall() {
    if (selected) {
      cockpit.dialWithGuard(selected.id, { id: selected.id, name: selected.name, phone: selected.phone, segment: selected.segment ?? "C" } as Lead);
    } else {
      cockpit.manualDialWithGuard();
    }
  }

  return (
    <div className="flex-1 overflow-y-auto flex flex-col items-center pt-4 pb-2">
      <div className="w-full" title={blocked ?? undefined}>
        <NumpadDialer
          value={manualPhone}
          onChange={setManualPhone}
          onDial={onCall}
          dialing={cockpit.manualDialing}
          disabled={readOnly}
          hasSelection={selected !== null}
        />
      </div>
      <DialMatches text={manualPhone} readOnly={readOnly} selectedId={selected?.id ?? null} onSelect={onPick} />
      <div className="mt-3 w-full px-1 xl:hidden">
        <DialChecks phone={manualPhone} dial={dialCheck} yourName={yourName} todayBy={todayBy} />
      </div>
    </div>
  );
}
