"use client";
import { useEffect, useRef, useState } from "react";
import { KbDialog } from "@/components/agents/KbDialog";
import { BTN_PRIMARY, BTN_SECONDARY, ErrorNote, LoadingRows } from "@/components/agents/ui";
import { MobileRecordCard, MobileRecordField, MobileRecordGrid, MobileRecordHeader } from "@/components/MobileRecord";
import type { ConfigApplied, ConfigReview, ConfigReviewRow } from "@/lib/configChangesApi";
import { cn } from "@/lib/utils";
import {
  KEEP_MEMORY_TEXT,
  MIGRATION_TEXT,
  START_REVIEW,
  canConfirm,
  confirmLabel,
  createReviewController,
  dialogTitle,
  rowPrices,
  type ReviewKind,
  type ReviewState,
} from "@/components/agents/configChanges";

const ChangedBadge = () => (
  <span className="ml-1.5 inline-block rounded-full bg-primary px-1.5 py-0.5 text-[10px] font-semibold uppercase text-white">
    Changed
  </span>
);

function Value({ name, price }: { name: string; price?: string }) {
  return (
    <>
      <span className="block break-words">{name}</span>
      {price && <span className="mt-0.5 block text-xs font-normal text-ink-secondary">{price}</span>}
    </>
  );
}

/** Table from `sm` up, stacked cards on a phone (no sideways scroll). */
function Rows({ rows }: { rows: ConfigReviewRow[] }) {
  return (
    <>
      <table className="hidden w-full table-fixed text-left text-sm sm:table">
        <thead className="text-xs text-ink-secondary">
          <tr>
            {["Setting", "Current", "Proposed"].map((h) => (
              <th key={h} scope="col" className="px-2 py-1.5 font-medium">{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const prices = rowPrices(row);
            return (
              <tr key={row.field} data-row={row.field} data-changed={row.changed} className={cn("border-t border-border-subtle align-top", row.changed && "bg-primary-50")}>
                <th scope="row" className="px-2 py-2 font-medium">
                  {row.label}
                  {row.changed && <ChangedBadge />}
                </th>
                <td className="px-2 py-2"><Value name={row.current.name} price={prices?.current} /></td>
                <td className={cn("px-2 py-2", row.changed && "font-semibold")}><Value name={row.proposed.name} price={prices?.proposed} /></td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <div className="space-y-2 sm:hidden">
        {rows.map((row) => {
          const prices = rowPrices(row);
          return (
            <MobileRecordCard key={row.field} className={cn("p-3", row.changed && "border-primary bg-primary-50")}>
              <MobileRecordHeader title={row.label} aside={row.changed ? <ChangedBadge /> : undefined} />
              <MobileRecordGrid className="mt-2 grid-cols-1 gap-2">
                <MobileRecordField label="Current" value={<Value name={row.current.name} price={prices?.current} />} />
                <MobileRecordField label="Proposed" value={<Value name={row.proposed.name} price={prices?.proposed} />} />
              </MobileRecordGrid>
            </MobileRecordCard>
          );
        })}
      </div>
    </>
  );
}

export function ConfigReviewBody({ state, onRetry }: { state: ReviewState; onRetry: () => void }) {
  const { review, phase, error } = state;
  if (phase === "failed") return <ErrorNote message={error} onRetry={onRetry} />;
  if (!review) {
    return (
      <div className="space-y-3">
        {error && <p role="alert" className="text-sm text-danger">{error}</p>}
        <LoadingRows rows={4} />
      </div>
    );
  }
  return (
    <div className="space-y-3">
      {review.business_name && <p className="text-xs text-ink-secondary">{review.business_name}</p>}
      {error && (
        <p role="alert" className="rounded-xl border border-danger/20 bg-danger/5 px-3 py-2 text-sm text-danger">{error}</p>
      )}
      <Rows rows={review.rows} />
      <p>{review.summary || KEEP_MEMORY_TEXT}</p>
      {review.memory.message && <p className="text-ink-secondary">{review.memory.message}</p>}
      {review.notes.length > 0 && (
        <ul className="list-disc space-y-1 pl-5 text-ink-secondary">
          {review.notes.map((note) => <li key={note}>{note}</li>)}
        </ul>
      )}
      {review.migration_needed && (
        <p role="alert" className="rounded-xl border border-amber-300 bg-amber-50 px-3 py-2 text-amber-800">{MIGRATION_TEXT}</p>
      )}
      {review.blockers.length > 0 && (
        <ul role="alert" className="space-y-1 rounded-xl border border-danger/20 bg-danger/5 px-3 py-2 text-danger">
          {review.blockers.map((b) => <li key={b.code}>{b.message}</li>)}
        </ul>
      )}
    </div>
  );
}

export function ConfigReviewFooter({
  kind,
  state,
  onCancel,
  onConfirm,
}: {
  kind: ReviewKind;
  state: ReviewState;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  const saving = state.phase === "saving";
  const ready = state.phase === "ready" && !!state.review && canConfirm(state.review);
  return (
    <>
      <button type="button" onClick={onCancel} disabled={saving} className={BTN_SECONDARY} data-autofocus>
        Cancel
      </button>
      <button type="button" onClick={onConfirm} disabled={!ready} aria-busy={saving} className={BTN_PRIMARY}>
        {saving ? "Saving…" : confirmLabel(kind)}
      </button>
    </>
  );
}

/** Opening this saves nothing; only the confirm button does. */
export function ConfigReviewDialog({
  characterId,
  characterName,
  kind,
  load,
  confirm,
  onClose,
  onDone,
}: {
  characterId: string;
  /** Shown in the heading while the review is still loading. */
  characterName?: string;
  kind: ReviewKind;
  load: () => Promise<ConfigReview>;
  confirm: (review: ConfigReview) => Promise<ConfigApplied>;
  onClose: () => void;
  onDone: (applied: ConfigApplied) => void;
}) {
  const [state, setState] = useState<ReviewState>(START_REVIEW);
  // Callers pass inline arrows: keep the latest without reloading on every render.
  const latest = useRef({ load, confirm, onDone });
  latest.current = { load, confirm, onDone };
  const [controller, setController] = useState<ReturnType<typeof createReviewController> | null>(null);

  useEffect(() => {
    let alive = true;
    const next = createReviewController({
      load: () => latest.current.load(),
      confirm: (review) => latest.current.confirm(review),
      onState: (s) => alive && setState(s),
      onDone: (applied) => alive && latest.current.onDone(applied),
    });
    setController(next);
    void next.reload();
    return () => {
      alive = false;
    };
  }, [characterId]);

  const name = state.review?.character.name ?? characterName ?? "this character";
  const close = () => {
    if (!controller?.saving()) onClose();
  };

  return (
    <KbDialog
      open
      title={dialogTitle(kind, name)}
      onClose={close}
      footer={<ConfigReviewFooter kind={kind} state={state} onCancel={close} onConfirm={() => void controller?.submit()} />}
    >
      <ConfigReviewBody state={state} onRetry={() => void controller?.reload()} />
    </KbDialog>
  );
}
