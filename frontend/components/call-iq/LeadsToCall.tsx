"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { ChevronDown } from "lucide-react";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";
import { useAuthRole } from "@/app/dashboard/contexts/AuthRoleContext";
import { getLeadLists, type CallList, type LeadsToCallResponse, type LivePerson } from "@/lib/callIqApi";
import { Card } from "./CallIqShell";
import { CallButton, useDial } from "./LiveLists";
import { MoveLeadsSheet } from "./MoveLeadsSheet";
import {
  ANY_LANGUAGE, SHARING_LINE, countLabel, filterByLanguage, givenToLine, kindLabel, languageLabel, languagesIn, retryLines,
  settingsAccess,
} from "./leadsToCallLogic";
import { useCallIqData } from "./useCallIqData";

const SETTINGS_HREF = "/dashboard/settings/telecalling-behavior";

function ListRows({ list }: { list: CallList }) {
  const dial = useDial();
  const [language, setLanguage] = useState(ANY_LANGUAGE);
  const chips = useMemo(() => languagesIn(list.rows), [list.rows]);
  const rows = filterByLanguage(list.rows, language);
  return (
    <div className="mt-2 border-t border-black/5 pt-2">
      {chips.length > 1 ? (
        <div className="flex flex-wrap gap-1.5" role="group" aria-label="Language">
          {chips.map((l) => (
            <button
              key={l}
              type="button"
              aria-pressed={language === l}
              onClick={() => setLanguage(l)}
              className={cn(
                "h-8 rounded-full px-3 font-label text-xs font-bold ring-1",
                language === l ? "bg-primary text-white ring-primary" : "bg-white text-ink-secondary ring-slate-200 hover:bg-black/5",
              )}
            >
              {languageLabel(l)}
            </button>
          ))}
        </div>
      ) : null}
      {rows.length === 0 ? (
        <p className="mt-2 font-label text-sm text-ink-secondary">No leads in this language.</p>
      ) : (
        <ul className="mt-1 divide-y divide-black/5">
          {rows.map((r) => (
            <li key={r.lead_id} className="flex items-center justify-between gap-3 py-2">
              <div className="min-w-0">
                <div className="flex min-w-0 items-center gap-2">
                  <p className="min-w-0 truncate font-label text-sm font-bold text-primary">{r.name || "Unnamed"} · {r.phone}</p>
                  <span className="shrink-0 rounded-full bg-slate-100 px-2 py-0.5 font-label text-[11px] font-bold text-slate-700 ring-1 ring-slate-200">
                    {languageLabel(r.language)}
                  </span>
                </div>
                <p className="truncate font-label text-xs text-ink-secondary">{r.caller_name ? `With ${r.caller_name}` : "Not given yet"}</p>
              </div>
              <CallButton onClick={() => dial({ leadId: r.lead_id, name: r.name, phone: r.phone })} />
            </li>
          ))}
          {list.count > list.rows.length && language === ANY_LANGUAGE ? (
            <li className="py-2 font-label text-xs text-ink-secondary">Showing the {list.rows.length} that waited longest of {list.count}.</li>
          ) : null}
        </ul>
      )}
    </div>
  );
}

function ListItem({ list, open, onToggle, canGive, onGive }: {
  list: CallList; open: boolean; onToggle: () => void; canGive: boolean; onGive: () => void;
}) {
  return (
    <li className="py-3">
      <div className="flex items-start gap-2">
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={open}
          className="flex min-h-10 min-w-0 flex-1 items-start gap-2 rounded-lg text-left hover:bg-black/[0.03]"
        >
          <ChevronDown size={16} aria-hidden className={cn("mt-1 shrink-0 text-ink-secondary transition-transform", open ? "" : "-rotate-90")} />
          <span className="min-w-0 flex-1">
            <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
              <span className="min-w-0 break-words font-label text-sm font-bold text-primary">{list.label}</span>
              <span className="shrink-0 rounded-full bg-sky-50 px-2 py-0.5 font-label text-[11px] font-bold text-sky-900 ring-1 ring-sky-200">
                {kindLabel(list.kind)}
              </span>
            </span>
            <span className="mt-0.5 block break-words font-label text-xs text-ink-secondary">
              <span className="font-bold text-primary">{countLabel(list.count)}</span> · {givenToLine(list)}
            </span>
          </span>
        </button>
        {canGive && list.count > 0 ? (
          <button type="button" onClick={onGive} className="inline-flex min-h-10 shrink-0 items-center rounded-lg px-3 font-label text-sm font-bold text-primary hover:bg-black/5">
            Change
          </button>
        ) : null}
      </div>
      {open ? (
        list.rows.length ? <ListRows list={list} /> : <p className="mt-2 pl-6 font-label text-sm text-ink-secondary">Nothing waiting on this list.</p>
      ) : null}
    </li>
  );
}

function HowShared() {
  const { role, permissions } = useAuthRole();
  const access = settingsAccess(role, permissions);
  // Only people who may read the telecalling settings fetch them; everyone else does not see this part.
  const { data: config } = useCallIqData(() => api.settings.getTelecallingConfig(), "telecalling-config", access.view);
  if (!access.view || !config) return null;
  const canEdit = access.edit;
  return (
    <div className="mt-3 grid gap-3 border-t border-black/5 pt-3 sm:grid-cols-2">
      <div className="min-w-0">
        <h3 className="font-label text-xs font-bold uppercase tracking-wide text-ink-secondary">How leads are shared</h3>
        <p className="mt-1 break-words font-label text-sm text-ink-secondary">{SHARING_LINE}</p>
      </div>
      <div className="min-w-0">
        <h3 className="font-label text-xs font-bold uppercase tracking-wide text-ink-secondary">Retry rules</h3>
        <ul className="mt-1 space-y-0.5 font-label text-sm text-ink-secondary">
          {retryLines(config.max_call_attempts).map((t) => <li key={t} className="break-words">{t}</li>)}
        </ul>
      </div>
      {canEdit ? (
        <Link href={SETTINGS_HREF} className="font-label text-sm font-bold text-primary underline-offset-2 hover:underline sm:col-span-2">Change</Link>
      ) : null}
    </div>
  );
}

/**
 * The "Leads to call" card on the Live board: lists that fill themselves, beside Callbacks due and Hot leads.
 * `refreshKey` changes when leads moved elsewhere on the board (reload the lists); `onGiven` runs after a list
 * was given (the board reloads its own numbers).
 */
export function LeadsToCall({ people, canGive, refreshKey = 0, onGiven }: {
  people: LivePerson[]; canGive: boolean; refreshKey?: number; onGiven?: () => void;
}) {
  const { data, err, reload } = useCallIqData<LeadsToCallResponse>(getLeadLists, "lists");
  const firstKey = useRef(refreshKey);
  useEffect(() => {
    if (refreshKey !== firstKey.current) reload();
  }, [refreshKey, reload]);
  const [openKey, setOpenKey] = useState<string | null>(null);
  const [giving, setGiving] = useState<CallList | null>(null);
  const lists = data?.lists ?? [];
  return (
    <Card className="lg:col-span-2">
      <h2 className="font-display text-base font-bold text-primary">Leads to call</h2>
      {!data && err ? (
        <p className="mt-2 font-label text-sm text-ink-secondary">
          This did not load. <button type="button" onClick={reload} className="font-bold text-primary underline">Try again</button>
        </p>
      ) : !data ? (
        <p className="mt-2 font-label text-sm text-ink-secondary">Loading...</p>
      ) : (
        <ul className="mt-1 divide-y divide-black/5">
          {lists.map((l) => (
            <ListItem
              key={l.key}
              list={l}
              open={openKey === l.key}
              onToggle={() => setOpenKey(openKey === l.key ? null : l.key)}
              canGive={canGive}
              onGive={() => setGiving(l)}
            />
          ))}
        </ul>
      )}
      <HowShared />
      {giving ? <MoveLeadsSheet list={giving} people={people} onClose={() => setGiving(null)}
          onMoved={() => { reload(); onGiven?.(); }} /> : null}
    </Card>
  );
}
