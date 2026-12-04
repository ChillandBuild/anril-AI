"use client";

import { useState } from "react";

export type PreviewLine = { name: string; blurb: string };

/**
 * A picture of what a new customer sees on WhatsApp. Nothing here talks to the server.
 * Two businesses show as two buttons; three or more show one "Choose" button that opens a list.
 */
export function BusinessPreview({ welcome, lines }: { welcome: string; lines: PreviewLine[] }) {
  const [open, setOpen] = useState(false);
  const shown = lines.filter((l) => l.name.trim());

  if (shown.length < 2) {
    return <p className="text-sm text-ink-muted">Add a second business to see how the choice looks to your customers.</p>;
  }
  const BTN = "min-h-11 w-full rounded-lg bg-white px-3 text-center text-sm font-semibold text-[#027eb5] shadow-sm";
  return (
    <div className="max-w-sm rounded-2xl bg-[#e7ded3] p-3" aria-label="Preview of the welcome message">
      <div className="rounded-xl rounded-tl-sm bg-white px-3 py-2 text-sm text-ink shadow-sm">
        {welcome.trim() || "Welcome! What are you here for?"}
      </div>
      <div className="mt-1 space-y-1">
        {shown.length === 2 ? (
          shown.map((l, i) => (
            <button key={i} type="button" className={BTN} tabIndex={-1}>{l.name.trim()}</button>
          ))
        ) : (
          <button type="button" className={BTN} onClick={() => setOpen((o) => !o)} aria-expanded={open}>
            Choose
          </button>
        )}
      </div>
      {open && shown.length > 2 ? (
        <ul className="mt-2 divide-y divide-border/60 overflow-hidden rounded-xl bg-white shadow-sm" aria-label="Choices">
          {shown.map((l, i) => (
            <li key={i} className="px-3 py-2">
              <p className="text-sm font-semibold text-ink">{l.name.trim()}</p>
              {l.blurb.trim() ? <p className="text-xs text-ink-muted">{l.blurb.trim()}</p> : null}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
