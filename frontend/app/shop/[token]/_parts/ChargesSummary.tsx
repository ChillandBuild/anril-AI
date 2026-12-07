"use client";

import { chargeRows, type Quote } from "@/lib/shopApi";

// Items, delivery, COD charge, GST and the total: every number is the server's, shown before the button.

export function ChargesSummary({ quote, stale }: { quote: Quote | undefined; stale?: boolean }) {
  if (!quote) {
    return (
      <div className="space-y-2.5" aria-busy="true" aria-label="Working out the total">
        {[0, 1, 2].map((i) => (
          <div key={i} className="flex justify-between">
            <span className="h-4 w-24 animate-pulse rounded bg-[#EEF2F1]" />
            <span className="h-4 w-14 animate-pulse rounded bg-[#EEF2F1]" />
          </div>
        ))}
      </div>
    );
  }
  const { rows, total, gstNote } = chargeRows(quote);
  return (
    <div className={`text-[14px] transition-opacity ${stale ? "opacity-50" : ""}`} aria-busy={stale || undefined}>
      <dl>
        {rows.map((r) => (
          <div key={r.label} className="flex justify-between py-1">
            <dt className="text-[#4A5954]">{r.label}</dt>
            <dd className={`tabular-nums ${r.value === "Free" ? "font-semibold text-[#0E7A45]" : "text-[#13201C]"}`}>{r.value}</dd>
          </div>
        ))}
        <div className="mt-2 flex items-baseline justify-between border-t border-[#E6E9E8] pt-3">
          <dt className="text-[15px] font-bold text-[#13201C]">To pay</dt>
          <dd className="font-heading text-[18px] font-bold tabular-nums text-[#13201C]">{total}</dd>
        </div>
      </dl>
      {gstNote ? <p className="mt-1 text-right text-[12px] text-[#5F6A66]">{gstNote}</p> : null}
    </div>
  );
}
