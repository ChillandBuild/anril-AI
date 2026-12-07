"use client";

import { Loader2 } from "lucide-react";
import { ABOUT_MAX, BLURB_MAX, NAME_MAX, type BusinessLineFields } from "@/lib/businessLinesApi";

const INPUT = "min-h-11 w-full rounded-xl border border-border bg-white px-3 text-sm text-ink focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary disabled:bg-surface-subtle disabled:text-ink-muted";
const LABEL = "text-sm font-semibold text-ink";

/** One business: its name, one line, and the About text. Saves on its own. */
export function BusinessRow({
  idPrefix, value, onChange, nameError, serverError, canManage, canSave, saving, saveLabel, onSave, otherLabel, onOther,
}: {
  idPrefix: string;
  value: BusinessLineFields;
  onChange: (next: BusinessLineFields) => void;
  nameError: string | null;
  serverError: string | null;
  canManage: boolean;
  canSave: boolean;
  saving: boolean;
  saveLabel: string;
  onSave: () => void;
  otherLabel: string;
  onOther: () => void;
}) {
  const BTN = "min-h-11 rounded-xl px-4 text-sm font-semibold disabled:opacity-50";
  return (
    <div className="space-y-3 rounded-2xl border border-border/70 p-3 sm:p-4">
      <div>
        <label htmlFor={`${idPrefix}-name`} className={LABEL}>Business name</label>
        <input
          id={`${idPrefix}-name`} className={INPUT} value={value.name} maxLength={NAME_MAX} disabled={!canManage}
          aria-invalid={nameError ? true : undefined} aria-describedby={nameError ? `${idPrefix}-name-err` : undefined}
          onChange={(e) => onChange({ ...value, name: e.target.value })}
        />
        {nameError ? <p id={`${idPrefix}-name-err`} className="mt-1 text-sm text-danger">{nameError}</p> : null}
      </div>
      <div>
        <label htmlFor={`${idPrefix}-blurb`} className={LABEL}>One line about it</label>
        <input
          id={`${idPrefix}-blurb`} className={INPUT} value={value.blurb} maxLength={BLURB_MAX} disabled={!canManage}
          onChange={(e) => onChange({ ...value, blurb: e.target.value })}
        />
        <p className="mt-1 text-xs text-ink-muted">Shown under the name when a customer opens the list. {value.blurb.length}/{BLURB_MAX}</p>
      </div>
      <div>
        <label htmlFor={`${idPrefix}-about`} className={LABEL}>About this business</label>
        <textarea
          id={`${idPrefix}-about`} rows={4} maxLength={ABOUT_MAX} disabled={!canManage} value={value.about}
          className="w-full rounded-xl border border-border bg-white px-3 py-2 text-sm text-ink focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary disabled:bg-surface-subtle disabled:text-ink-muted"
          onChange={(e) => onChange({ ...value, about: e.target.value })}
        />
        <p className="mt-1 text-xs text-ink-muted">What the AI knows only when a customer is in this business. {value.about.length}/{ABOUT_MAX}</p>
      </div>
      {serverError ? <p className="text-sm text-danger" role="alert">{serverError}</p> : null}
      {canManage ? (
        <div className="flex flex-wrap gap-2">
          <button type="button" className={`${BTN} bg-primary text-white`} disabled={!canSave || saving} onClick={onSave}>
            {saving ? <Loader2 size={16} className="inline animate-spin" aria-hidden="true" /> : null} {saveLabel}
          </button>
          <button type="button" className={`${BTN} border border-border text-ink`} disabled={saving} onClick={onOther}>{otherLabel}</button>
        </div>
      ) : null}
    </div>
  );
}
