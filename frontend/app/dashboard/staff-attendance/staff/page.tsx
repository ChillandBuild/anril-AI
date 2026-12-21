"use client";

import { Suspense, useState } from "react";
import { X } from "lucide-react";
import { cn } from "@/lib/utils";
import { useAct, useAttendance, useScreen } from "../context";
import { useFilters } from "../filters";
import { NotYet } from "../parts";
import { ImportCard } from "./ImportCard";
import { People } from "./People";
import { Shifts } from "./Shifts";
import type { StaffScreen } from "./types";

interface Told { bad: boolean; text: string }

const welcomeText = (name: string, went: "sent" | "failed"): Told => (went === "sent"
  ? { bad: false, text: `Welcome sent to ${name} on WhatsApp. It says what is recorded at check-in and has an "I agree" button.` }
  : { bad: true, text: `The welcome could not be sent to ${name}. The WhatsApp template may not be approved yet. `
    + `Ask ${name} to send Hi to the attendance number: they agree there.` });

const importText = (added: number, skipped: number): Told => ({
  bad: skipped > 0,
  text: `Added ${added} from the file${skipped ? `, ${skipped} not added (correct them and import again)` : ""}.${
    added ? " A welcome goes to each of them on WhatsApp; the list shows who has agreed." : ""}`,
});

export default function StaffPage() {
  return <Suspense><Staff /></Suspense>;
}

function Staff() {
  const { me } = useAttendance();
  const { get, set } = useFilters();
  const team = get("team");
  const { data, error, reload } = useScreen<StaffScreen>("staff", { team });
  const { act, busy } = useAct(reload);
  const [told, setTold] = useState<Told | null>(null);

  if (!data) return <NotYet error={error} onRetry={() => void reload()} />;
  return (
    <div className="space-y-4">
      {error ? <NotYet error={error} onRetry={() => void reload()} /> : null}
      {told ? (
        <div role="status" className={cn("flex items-start justify-between gap-3 rounded-card p-3 text-sm",
          told.bad ? "bg-amber-50 text-amber-900" : "bg-primary-50 text-ink")}>
          <p className="py-2">{told.text}</p>
          <button type="button" aria-label="Close this message" onClick={() => setTold(null)}
            className="flex h-10 w-10 shrink-0 items-center justify-center">
            <X size={16} aria-hidden />
          </button>
        </div>
      ) : null}
      <People data={data} act={act} busy={busy} onRefused={() => void reload()} onWelcome={(name, went) => setTold(welcomeText(name, went))}
        onTeam={(picked) => set({ team: picked })} />
      {data.can_add ? (
        <ImportCard ownOffice={me.role === "branch_manager"} salary={data.shows_salary} today={data.today}
          onAdded={(added, skipped) => {
            setTold(importText(added, skipped));
            void reload();
          }} />
      ) : null}
      <Shifts data={data} act={act} busy={busy} />
    </div>
  );
}
