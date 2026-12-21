"use client";

import { useState, type FormEvent } from "react";
import { useAct, useScreen } from "../context";
import { busyLabel } from "../forms";
import { NotYet } from "../parts";
import { DriveCard } from "./DriveCard";
import { SettingsCards } from "./SettingsCards";
import { TemplatesCard } from "./TemplatesCard";
import type { SettingsData } from "./types";

/** Every value the server gave, as the form shows and sends it. wa_number is never sent: Anril's team picks it. */
function textsOf({ values, switches }: SettingsData): Record<string, string> {
  const texts = Object.fromEntries(Object.entries(values).map(([key, value]) => [key, String(value ?? "")]));
  for (const s of switches) texts[s.key] = s.on ? "1" : "0";
  delete texts.wa_number;
  return texts;
}

export default function SettingsPage() {
  const { data, error, reload } = useScreen<SettingsData>("settings");
  const { act, busy } = useAct(reload);
  const [edits, setEdits] = useState<Record<string, string>>({});

  if (!data) return <NotYet error={error} onRetry={() => void reload()} />;

  const saved = textsOf(data);
  const draft = { ...saved, ...edits };
  const changed = Object.fromEntries(Object.entries(edits).filter(([key, value]) => value !== saved[key]));
  const dirty = Object.keys(changed).length > 0;

  const save = async (e: FormEvent) => {
    e.preventDefault();
    // Only what was changed (partial: the server keeps every setting not sent), so an old copy of this page can't undo a change
    // someone else saved meanwhile. The summary times always go: the server checks them on every save.
    const form = { ...changed, summary_morning: draft.summary_morning, summary_evening: draft.summary_evening, partial: "1" };
    if (!(await act("settings", form, { done: "Settings saved." }))) return;
    // The saved texts come from the server now (it may have tidied them); what was typed while saving stays.
    setEdits((now) => Object.fromEntries(Object.entries(now).filter(([key, value]) => value !== draft[key])));
  };

  return (
    <div className="max-w-3xl space-y-4">
      <form onSubmit={(e) => void save(e)} aria-label="Settings" className="space-y-4">
        <SettingsCards data={data} f={{ draft, limits: data.limits, set: (key, value) => setEdits((now) => ({ ...now, [key]: value })) }} />
        <div className={"sticky bottom-[calc(var(--mobile-nav-h)+env(safe-area-inset-bottom,0px)+0.5rem)] z-10 lg:bottom-3 "
          + "flex items-center justify-between gap-3 rounded-2xl border border-border-subtle bg-white p-3 shadow-lg"}>
          <p role="status" className="text-sm font-semibold text-ink">{dirty ? "Changes not saved yet" : "All changes are saved"}</p>
          <div className="flex gap-2">
            {dirty ? (
              <button type="button" className="btn-ghost min-h-10" disabled={busy !== null} onClick={() => setEdits({})}>Undo</button>
            ) : null}
            <button type="submit" className="btn-primary min-h-10" disabled={busy !== null}>
              {busyLabel(busy, "settings", "Save settings", "Saving…")}
            </button>
          </div>
        </div>
      </form>
      {data.drive.configured ? <DriveCard drive={data.drive} act={act} busy={busy} unsaved={dirty} /> : null}
      <TemplatesCard templates={data.templates} />
    </div>
  );
}
