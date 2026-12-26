"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { BTN_SECONDARY, CARD, ErrorNote, LoadingRows } from "@/components/agents/ui";
import { ConfigReviewDialog } from "@/components/agents/ConfigReviewDialog";
import { configChangesApi, type ConfigApplied, type ConfigHistoryEntry, type ConfigReview } from "@/lib/configChangesApi";
import { formatDateTime } from "@/lib/utils";
import {
  START_HISTORY,
  createHistoryLoader,
  restoredText,
  sortEntries,
  type HistoryState,
} from "@/components/agents/configChanges";

function Entry({
  entry,
  canRestore,
  onRestore,
}: {
  entry: ConfigHistoryEntry;
  canRestore: boolean;
  onRestore: (entry: ConfigHistoryEntry) => void;
}) {
  const { engine, writer, reply, fallback } = entry.config;
  const { memory_extraction, weekly_tidy, memory_categories, retrieval_config, memory_decay, memory_expiration_date } = entry.details ?? {};
  const models: [string, string][] = [
    ["Memory engine", engine.name],
    ["Memory writer", writer.name],
    ["Reply model", reply.name],
    ["Fallback", fallback.length ? fallback.map((m) => m.name).join(", ") : "None"],
    ...(weekly_tidy ? [["Weekly tidy-up", weekly_tidy.name] as [string, string]] : []),
    ...(memory_extraction ? [["Extraction rules", memory_extraction.name] as [string, string]] : []),
    ...(memory_categories ? [["Categories", memory_categories.name] as [string, string]] : []),
    ...(retrieval_config ? [["Retrieval", retrieval_config.name] as [string, string]] : []),
    ...(memory_decay ? [["Decay", memory_decay.name] as [string, string]] : []),
    ...(memory_expiration_date ? [["Expiration date", memory_expiration_date.name] as [string, string]] : []),
  ];
  const reasonId = `restore-reason-${entry.id}`;
  return (
    <li className={CARD} data-entry={entry.version}>
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-semibold text-ink">Version {entry.version}</h3>
        {entry.is_current && (
          <span className="rounded-full bg-success/10 px-2 py-0.5 text-xs font-medium text-success">Live now</span>
        )}
      </div>
      <p className="mt-0.5 break-words text-xs text-ink-secondary">
        <time dateTime={entry.at}>{formatDateTime(entry.at)}</time> · {entry.by.name} · {entry.origin}
      </p>
      {entry.changed.length > 0 && (
        <ul className="mt-3 space-y-1 text-sm text-ink">
          {entry.changed.map((c, i) => (
            <li key={`${c.field}-${i}`} className="break-words">
              <span className="font-medium">{c.label}:</span> {c.from ?? "None"} → {c.to ?? "None"}
            </li>
          ))}
        </ul>
      )}
      <dl className="mt-3 grid grid-cols-1 gap-x-4 gap-y-2 rounded-xl bg-surface-low px-3 py-2.5 sm:grid-cols-2">
        {models.map(([label, value]) => (
          <div key={label} className="min-w-0">
            <dt className="text-xs text-ink-secondary">{label}</dt>
            <dd className="break-words text-sm text-ink">{value}</dd>
          </div>
        ))}
      </dl>
      {canRestore && (
        <div className="mt-3">
          <button
            type="button"
            className={`${BTN_SECONDARY} w-full sm:w-auto`}
            disabled={!entry.restorable}
            aria-describedby={!entry.restorable && entry.not_restorable_reason ? reasonId : undefined}
            onClick={() => onRestore(entry)}
          >
            Restore this configuration
          </button>
          {!entry.restorable && entry.not_restorable_reason && (
            <p id={reasonId} className="mt-1 text-xs text-ink-secondary">{entry.not_restorable_reason}</p>
          )}
        </div>
      )}
    </li>
  );
}

function VersionCompare({ entries }: { entries: ConfigHistoryEntry[] }) {
  const sorted = sortEntries(entries);
  const [leftId, setLeftId] = useState(sorted[1]?.id ?? sorted[0]?.id ?? "");
  const [rightId, setRightId] = useState(sorted[0]?.id ?? "");
  if (sorted.length < 2) return null;
  const left = sorted.find((e) => e.id === leftId) ?? sorted[1];
  const right = sorted.find((e) => e.id === rightId) ?? sorted[0];
  const fields: { label: string; get: (e: ConfigHistoryEntry) => string }[] = [
    { label: "Memory engine", get: (e) => e.config.engine.name },
    { label: "Memory writer", get: (e) => e.config.writer.name },
    { label: "Reply model", get: (e) => e.config.reply.name },
    { label: "Fallback", get: (e) => (e.config.fallback.length ? e.config.fallback.map((m) => m.name).join(", ") : "None") },
    { label: "Weekly tidy-up", get: (e) => e.details?.weekly_tidy?.name ?? "Not recorded" },
    { label: "Memory extraction", get: (e) => e.details?.memory_extraction?.name ?? "Not recorded" },
    { label: "Memory categories", get: (e) => e.details?.memory_categories?.name ?? "Not recorded" },
    { label: "Retrieval settings", get: (e) => e.details?.retrieval_config?.name ?? "Not recorded" },
    { label: "Ranking decay", get: (e) => e.details?.memory_decay?.name ?? "Not recorded" },
    { label: "Memory retention", get: (e) => e.details?.retention_memory_days?.name ?? "Not recorded" },
    { label: "Chat retention", get: (e) => e.details?.retention_chat_days?.name ?? "Not recorded" },
    { label: "Memory expiration date", get: (e) => e.details?.memory_expiration_date?.name ?? "Not recorded" },
  ];
  return (
    <section className={`${CARD} space-y-3`} aria-label="Compare configuration versions">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold text-ink">Compare versions</h3>
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <label className="flex items-center gap-1.5 text-ink-secondary">
            <span>From</span>
            <select
              aria-label="Compare from version"
              value={left.id}
              onChange={(e) => setLeftId(e.target.value)}
              className="rounded-lg border border-border-subtle bg-white px-2 py-1 text-ink"
            >
              {sorted.map((e) => (
                <option key={e.id} value={e.id}>v{e.version}</option>
              ))}
            </select>
          </label>
          <span className="text-ink-muted">→</span>
          <label className="flex items-center gap-1.5 text-ink-secondary">
            <span>To</span>
            <select
              aria-label="Compare to version"
              value={right.id}
              onChange={(e) => setRightId(e.target.value)}
              className="rounded-lg border border-border-subtle bg-white px-2 py-1 text-ink"
            >
              {sorted.map((e) => (
                <option key={e.id} value={e.id}>v{e.version}</option>
              ))}
            </select>
          </label>
        </div>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[460px] text-left text-xs">
          <thead className="border-b border-border-subtle text-ink-muted">
            <tr>
              <th className="py-1.5 pr-3 font-medium">Setting</th>
              <th className="py-1.5 pr-3 font-medium">Version {left.version}</th>
              <th className="py-1.5 font-medium">Version {right.version}</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border-subtle">
            {fields.map(({ label, get }) => {
              const a = get(left);
              const b = get(right);
              const differs = a !== b;
              return (
                <tr key={label} className={differs ? "bg-primary/5" : undefined}>
                  <td className="py-1.5 pr-3 font-medium text-ink">{label}</td>
                  <td className="py-1.5 pr-3 break-words text-ink-secondary">{a}</td>
                  <td className={`py-1.5 break-words ${differs ? "font-semibold text-primary" : "text-ink-secondary"}`}>{b}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}

export function ConfigHistoryList({
  state,
  notice,
  onRetry,
  onRestore,
}: {
  state: HistoryState;
  notice: string;
  onRetry: () => void;
  onRestore: (entry: ConfigHistoryEntry) => void;
}) {
  const { history, loading, error } = state;
  return (
    <div className="space-y-3">
      {notice && (
        <p role="status" className="rounded-xl bg-success/10 px-4 py-3 text-sm text-success">{notice}</p>
      )}
      {error && <ErrorNote message={error} onRetry={onRetry} />}
      {!history && loading && <LoadingRows />}
      {history && history.entries.length === 0 && (
        <p className="text-sm text-ink-secondary">No settings changes yet.</p>
      )}
      {history && history.entries.length > 0 && (
        <ol className="space-y-3" aria-busy={loading}>
          {sortEntries(history.entries).map((entry) => (
            <Entry key={entry.id} entry={entry} canRestore={history.can_restore} onRestore={onRestore} />
          ))}
        </ol>
      )}
      {history && history.entries.length > 1 && <VersionCompare entries={history.entries} />}
    </div>
  );
}

/** What the restore dialog runs. The review's version is what gets sent back. */
export const restoreActions = (characterId: string, entryId: string) => ({
  load: () => configChangesApi.reviewRestore(characterId, entryId),
  confirm: (review: ConfigReview) => configChangesApi.restore(characterId, entryId, review.base_version),
});

export function ConfigHistory({
  characterId,
  onRestored,
}: {
  characterId: string;
  onRestored?: (applied: ConfigApplied) => void;
}) {
  const [state, setState] = useState<HistoryState>(START_HISTORY);
  const [target, setTarget] = useState<ConfigHistoryEntry | null>(null);
  const [notice, setNotice] = useState("");
  const loader = useRef<() => Promise<void>>(async () => {});

  useEffect(() => {
    let alive = true;
    setState(START_HISTORY);
    setTarget(null);
    setNotice("");
    loader.current = createHistoryLoader(
      () => configChangesApi.history(characterId),
      (s) => alive && setState(s),
    );
    void loader.current();
    return () => {
      alive = false;
    };
  }, [characterId]);

  const reload = useCallback(() => void loader.current(), []);
  // After a lost answer the save may have happened, so closing also refreshes the list.
  const close = () => {
    setTarget(null);
    reload();
  };

  return (
    <>
      <ConfigHistoryList
        state={state}
        notice={notice}
        onRetry={reload}
        onRestore={(entry) => {
          setNotice("");
          setTarget(entry);
        }}
      />
      {target && (
        <ConfigReviewDialog
          characterId={characterId}
          characterName={state.history?.character.name}
          kind="restore"
          {...restoreActions(characterId, target.id)}
          onClose={close}
          onDone={(applied) => {
            setNotice(restoredText(applied.config_version));
            close();
            onRestored?.(applied);
          }}
        />
      )}
    </>
  );
}
