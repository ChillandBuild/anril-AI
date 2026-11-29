"use client";

import { X } from "lucide-react";
import { cleanButtonLabel, cleanFooter, cleanHeader, footerBlockers, headerBlockers } from "../template-rules";
import { EN_IDS, MAX_BODY, englishBlockers } from "../template-english";
import type { EnglishDraft } from "../template-english";
import { detectVariables } from "../types";
import FieldMessages, { SampleInputs, useFixNotes } from "./field-messages";
import VariableInserter from "./variable-inserter";
import WhatsAppPreview from "./whatsapp-preview";

type Props = {
  name: string;
  draft: EnglishDraft;
  onChange: (next: EnglishDraft) => void;
  onRemove: () => void;
  /** Only a Text header has words to translate; a picture or file is reused as it is. */
  headerType: "NONE" | "TEXT" | "IMAGE" | "VIDEO" | "DOCUMENT";
  headerMediaUrl?: string;
  headerMediaPreview?: string;
  headerMediaName?: string;
  previewWithSamples: boolean;
  /** The original's words changed after translating. */
  stale?: boolean;
  onRetranslate?: () => void;
  busy?: boolean;
  error?: string | null;
};

/** "+ Add English version": the English words, filled in by Anril and editable, with their own preview. */
export default function EnglishVersion({ name, draft, onChange, onRemove, headerType, headerMediaUrl, headerMediaPreview, headerMediaName, previewWithSamples, stale, onRetranslate, busy, error }: Props) {
  const { notes, show } = useFixNotes();
  const hasTextHeader = headerType === "TEXT";
  const issues = englishBlockers(draft, hasTextHeader);
  const set = (patch: Partial<EnglishDraft>) => onChange({ ...draft, ...patch });
  const headerVars = hasTextHeader ? detectVariables(draft.header) : [];

  return (
    <div className="mt-3 rounded-2xl border border-primary-200 bg-primary-50/40 p-3 md:p-4" role="group" aria-label="English version">
      <div className="mb-3 flex items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="text-[13.5px] font-bold text-ink">English version</p>
          <p className="mt-0.5 text-[12px] text-ink-muted">
            Sent to Meta as its own template: <span className="break-all rounded bg-white px-1.5 py-0.5 font-mono font-semibold text-ink">{name || "…_en"}</span>
          </p>
        </div>
        <button type="button" onClick={onRemove} className="inline-flex h-8 shrink-0 items-center gap-1 rounded-lg px-2 text-[12.5px] font-semibold text-ink-muted hover:bg-red-50 hover:text-red-600">
          <X size={13} aria-hidden="true" /> Remove
        </button>
      </div>
      {stale && (
        <p className="mb-3 flex flex-wrap items-center gap-x-2 gap-y-1 rounded-lg bg-amber-50 px-3 py-2 text-[12.5px] text-amber-900">
          The original changed after translating. Translate again?
          <button type="button" onClick={onRetranslate} disabled={busy} className="font-bold text-primary hover:underline disabled:opacity-50">{busy ? "Translating…" : "Translate again"}</button>
        </p>
      )}
      {error && <p className="mb-3 text-[12px] text-red-700" role="alert">{error}</p>}
      <p className="mb-3 text-[12px] text-ink-muted">Anril translated this for you. Read it and change anything you like.</p>

      <div className="space-y-4">
        {hasTextHeader && (
          <div>
            <label htmlFor={EN_IDS.header} className="mb-1.5 block text-[13px] font-semibold text-ink">Header text <span className="font-normal text-ink-muted">· up to 60</span></label>
            <input
              id={EN_IDS.header}
              value={draft.header}
              onChange={(e) => {
                const cleaned = cleanHeader(e.target.value);
                show("header", cleaned.note);
                set({ header: cleaned.text });
              }}
              aria-describedby="template-header-en-messages"
              aria-invalid={issues.some((b) => b.fieldId === EN_IDS.header)}
              className="input"
            />
            <FieldMessages id="template-header-en-messages" note={notes.header} blockers={issues.filter((b) => b.fieldId === EN_IDS.header)} />
            {headerVars.length === 1 && !headerBlockers(draft.header, EN_IDS.header).length && (
              <>
                <SampleInputs
                  variables={[1]}
                  samples={{ 1: draft.headerSample }}
                  onChange={(next) => set({ headerSample: next[1] ?? "" })}
                  idPrefix="template-header-en-sample-"
                  label="Variable sample"
                  chipLabel={() => "Header {{1}}"}
                />
                <FieldMessages id="template-header-en-sample-messages" blockers={issues.filter((b) => b.fieldId === EN_IDS.headerSample)} />
              </>
            )}
          </div>
        )}

        <VariableInserter
          id={EN_IDS.body}
          label="Message text"
          value={draft.body}
          onChange={(body) => set({ body })}
          samples={draft.bodySamples}
          onSamplesChange={(bodySamples) => set({ bodySamples })}
          rows={5}
          maxLength={MAX_BODY}
        />
        <FieldMessages id="template-body-en-length" blockers={issues.filter((b) => b.fieldId === EN_IDS.body && b.message.startsWith("The message is"))} />

        <div>
          <label htmlFor={EN_IDS.footer} className="mb-1.5 block text-[13px] font-semibold text-ink">Footer <span className="font-normal text-ink-muted">· optional, up to 60</span></label>
          <input
            id={EN_IDS.footer}
            value={draft.footer}
            onChange={(e) => {
              const cleaned = cleanFooter(e.target.value);
              show("footer", cleaned.note);
              set({ footer: cleaned.text });
            }}
            aria-describedby="template-footer-en-messages"
            aria-invalid={footerBlockers(draft.footer, EN_IDS.footer).length > 0 || issues.some((b) => b.fieldId === EN_IDS.footer)}
            className="input"
          />
          <FieldMessages id="template-footer-en-messages" note={notes.footer} blockers={issues.filter((b) => b.fieldId === EN_IDS.footer)} />
        </div>

        {draft.buttons.length > 0 && (
          <div>
            <span className="mb-1.5 block text-[13px] font-semibold text-ink">Button text <span className="font-normal text-ink-muted">· links and numbers stay as they are</span></span>
            <div className="space-y-2">
              {draft.buttons.map((b, i) => (
                <div key={i}>
                  <input
                    id={EN_IDS.button(i)}
                    value={b.text}
                    onChange={(e) => {
                      const cleaned = cleanButtonLabel(e.target.value);
                      show(`btn-${i}`, cleaned.note);
                      set({ buttons: draft.buttons.map((x, xi) => (xi === i ? { ...x, text: cleaned.text } : x)) });
                    }}
                    aria-label={`Button ${i + 1} text in English`}
                    aria-describedby={`en-btn-${i}-messages`}
                    className="input text-sm"
                  />
                  <FieldMessages id={`en-btn-${i}-messages`} note={notes[`btn-${i}`]} blockers={issues.filter((x) => x.fieldId === EN_IDS.button(i))} />
                </div>
              ))}
            </div>
          </div>
        )}
      </div>

      <div className="mt-4 max-w-sm">
        <p className="mb-2 text-[13px] font-bold text-ink">English preview</p>
        <WhatsAppPreview
          headerType={headerType === "NONE" || headerType === "TEXT" ? undefined : headerType}
          headerText={hasTextHeader ? draft.header : undefined}
          headerMediaUrl={headerMediaUrl || undefined}
          headerMediaPreview={headerMediaPreview}
          headerMediaName={headerMediaName}
          bodyText={draft.body}
          bodySamples={previewWithSamples ? draft.bodySamples : undefined}
          headerSample={previewWithSamples ? draft.headerSample : undefined}
          footerText={draft.footer || undefined}
          buttons={draft.buttons.map((b) => ({ type: b.type, text: b.type === "ONE_TAP" ? (b.autofill_text || "Autofill") : b.text, url: b.url, phone: b.phone }))}
        />
      </div>
    </div>
  );
}
