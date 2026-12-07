"use client";

import { SwitchPill } from "@/components/ui/controls";

/** "Do you keep stock of goods?": applies when the page's Save is pressed, never on its own. */
export function KeepsStockSection({
  value,
  onChange,
  canManage,
}: {
  value: boolean;
  onChange: (next: boolean) => void;
  canManage: boolean;
}) {
  return (
    <section className="rounded-2xl border border-border/70 bg-white p-5 shadow-[0_1px_2px_rgba(28,25,23,0.03)]">
      <div className="mb-4">
        <h2 className="font-display text-base font-bold text-ink">Stock</h2>
        <p className="font-body text-xs text-ink-secondary">
          Turn this on if you hold goods you count and reorder, like a shop or a godown.
        </p>
      </div>

      <div className="flex items-start justify-between gap-4 rounded-xl border border-border bg-surface-low p-4">
        <div>
          <p className="font-label text-sm font-semibold text-ink">Do you keep stock of goods?</p>
          <p className="mt-1 max-w-md font-body text-xs leading-relaxed text-ink-secondary">
            {value
              ? "On: Anril shows stock counts, batches, purchases and suppliers, barcode labels and low-stock alerts, and the AI handles items that are sold out."
              : "Off: stock screens and wording are hidden. Right for services such as an astrologer, a school or a salon. Nothing is deleted, so you can turn it back on."}
          </p>
        </div>
        <SwitchPill on={value} disabled={!canManage} onChange={onChange} aria-label="Do you keep stock of goods?" />
      </div>
    </section>
  );
}
