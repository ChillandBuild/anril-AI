"use client";

import Link from "next/link";
import { ConsistencyPanel } from "@/components/ConsistencyPanel";
import { ANCHOR_CONFLICTS, ANCHOR_FAILED, ANCHOR_TEMPLATES } from "./brainLogic";
import { FailedFileRow } from "./FailedFileRow";
import { ROW_BUTTON_CLASS, ROW_LINK_CLASS, WaitingRow } from "./WaitingRow";
import type { BrainWaiting } from "./types";

interface WaitingOnYouProps {
  waiting: BrainWaiting;
  canManage: boolean;
  isOwner: boolean;
  /** Bumped after an approval; the conflicts panel re-reads when it changes. */
  panelKey: number;
  /** The conflicts panel changed something (fix, dismiss, restore): announce it so the count and the hub reload. */
  onConflictsChanged: () => void;
  onTest?: () => void;
}

function GroupLabel({ id, title, count }: { id?: string; title: string; count: number }) {
  return (
    <h3 id={id} className="scroll-mt-20 flex items-center gap-2 pb-1.5 font-label text-[11px] font-bold uppercase tracking-wider text-ink-muted">
      {title}
      <span className="rounded-full bg-border-subtle px-2 py-0.5 font-label text-[10px] font-bold normal-case tracking-normal text-ink-secondary">
        {count}
      </span>
    </h3>
  );
}

export function WaitingOnYou({ waiting, canManage, isOwner, panelKey, onConflictsChanged, onTest }: WaitingOnYouProps) {
  const rejected = waiting.rejected_templates;
  return (
    <section className="scroll-mt-20 min-w-0 rounded-2xl border border-border bg-white p-4 sm:p-5">
      <div className="flex flex-col gap-4">
        {waiting.count === 0 && (
          <div className="flex flex-col items-start gap-2">
            <p className="font-body text-sm text-ink-secondary">Nothing is waiting on you. After making a change, test a customer question to check the answer.</p>
            {onTest && <button type="button" onClick={onTest} className={ROW_BUTTON_CLASS}>Test an answer</button>}
          </div>
        )}

        <div id={ANCHOR_CONFLICTS} className="scroll-mt-20">
          <GroupLabel title="Things that disagree" count={waiting.consistency_count} />
          <ConsistencyPanel
            embedded
            canManage={canManage}
            isOwner={isOwner}
            reloadSignal={panelKey}
            onChanged={onConflictsChanged}
          />
        </div>

        {waiting.failed_files.length > 0 && (
          <div>
            <GroupLabel id={ANCHOR_FAILED} title="Files Anril could not read" count={waiting.failed_files.length} />
            <ul className="flex flex-col gap-2">
              {waiting.failed_files.map((file) => (
                <FailedFileRow key={file.id} file={file} />
              ))}
            </ul>
          </div>
        )}

        {rejected.length > 0 && (
          <div>
            <GroupLabel id={ANCHOR_TEMPLATES} title="Templates WhatsApp rejected" count={rejected.length} />
            <ul className="flex flex-col gap-2">
              {rejected.map((template, index) => (
                <WaitingRow key={template.id ?? index} title={template.name ?? "A message template"} meta="Rejected by WhatsApp">
                  <Link href="/dashboard/templates" className={ROW_LINK_CLASS}>
                    Open templates
                  </Link>
                </WaitingRow>
              ))}
            </ul>
          </div>
        )}
      </div>
    </section>
  );
}
